import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.exc import IntegrityError

from app.core.events import DomainEvent
from app.core.idempotency import EventDeduplicator
from app.models.client_goal import ClientGoal
from app.models.client_memory_profile import ClientMemoryProfile
from app.models.coach_session import CoachSession
from app.models.coaching_summary import CoachingSummary
from app.models.document import Document
from app.models.outbox_event import OutboxEvent
from app.services.document_service import DocumentService
from app.workers.coaching_workers import CoachingEventConsumers


def _make_async_session_ctx(mock_db):
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=mock_db)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx


class Slice6WorkerAndModelHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_uploaded_handler_skips_terminal_coach_session_without_failing_in_except(self):
        session_id = uuid.uuid4()
        completed_session = CoachSession(
            id=session_id,
            user_id=7,
            title="Already Done",
            file_type="document",
            processing_status="completed",
        )
        mock_db = AsyncMock()
        sel_res = MagicMock()
        sel_res.scalar_one_or_none.return_value = completed_session
        mock_db.execute = AsyncMock(return_value=sel_res)

        consumers = CoachingEventConsumers(
            llm_service=MagicMock(),
            embedding_service=MagicMock(),
            vector_store=MagicMock(),
            document_service=MagicMock(),
        )
        ev = DomainEvent(
            event_type="coach.session.uploaded",
            tenant_user_id=7,
            payload={"session_id": str(session_id), "user_id": 7, "file_type": "document"},
        )

        with patch(
            "app.workers.coaching_workers.AsyncSessionLocal",
            return_value=_make_async_session_ctx(mock_db),
        ):
            # Must not raise InvalidStateTransitionError (completed -> transcribing -> failed)
            await consumers.handle_coach_session_uploaded.__wrapped__(consumers, ev)

        self.assertEqual(completed_session.processing_status, "completed")
        self.assertEqual(mock_db.execute.await_count, 1)

    async def test_transcribed_handler_aborts_before_profile_mutation_if_extracting_cas_loses(self):
        session_id = uuid.uuid4()
        session = CoachSession(
            id=session_id,
            user_id=7,
            title="Session",
            file_type="document",
            processing_status="extracting",
        )
        sel_res = MagicMock()
        sel_res.scalar_one_or_none.return_value = session
        cas_extract_to_index = MagicMock()
        cas_extract_to_index.rowcount = 0  # Reclaimed concurrently

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(side_effect=[sel_res, cas_extract_to_index])

        consumers = CoachingEventConsumers(
            llm_service=MagicMock(generate=AsyncMock(return_value='{"executive_summary": "S", "stakeholders": [], "leadership_patterns": [], "longitudinal_goals": []}')),
            embedding_service=MagicMock(),
            vector_store=MagicMock(),
            document_service=MagicMock(),
        )
        ev = DomainEvent(
            event_type="coach.session.transcribed",
            tenant_user_id=7,
            payload={"session_id": str(session_id), "user_id": 7, "transcript": "Hello", "title": "Session"},
        )

        with patch(
            "app.workers.coaching_workers.AsyncSessionLocal",
            return_value=_make_async_session_ctx(mock_db),
        ):
            await consumers.handle_coach_session_transcribed.__wrapped__(consumers, ev)

        # Should stop immediately after CAS failure (no profile SELECT/mutation)
        self.assertEqual(mock_db.execute.await_count, 2)
        self.assertEqual(session.processing_status, "extracting")

    async def test_idempotency_db_claim_rejects_racing_second_worker_when_redis_unavailable(self):
        dedup = EventDeduplicator(ttl_seconds=3600)
        dedup._get_redis = AsyncMock(return_value=None)

        session_a = AsyncMock()
        session_a.add = MagicMock()
        session_a.commit = AsyncMock()
        res_a = MagicMock()
        res_a.scalar_one_or_none.return_value = None
        session_a.execute = AsyncMock(return_value=res_a)

        session_b = AsyncMock()
        session_b.add = MagicMock()
        session_b.commit = AsyncMock(side_effect=IntegrityError("dup", {}, Exception("unique")))
        res_b = MagicMock()
        res_b.scalar_one_or_none.return_value = None
        session_b.execute = AsyncMock(return_value=res_b)

        sessions = [_make_async_session_ctx(session_b)]
        # Make second worker hit DB IntegrityError on upfront claim
        with patch("app.core.idempotency.AsyncSessionLocal", side_effect=sessions):
            async with dedup.acquire("ev-race-1", "handler_x") as should_process:
                self.assertFalse(should_process)

    async def test_goal_concurrent_insert_integrity_error_recovers_via_savepoint(self):
        goal_id = uuid.uuid4()
        existing_goal = ClientGoal(
            id=goal_id,
            user_id=7,
            title="Delegate weekly sync",
            status="committed",
            readiness_stage="preparing",
            version=1,
            evidence_log=[],
        )
        profile = ClientMemoryProfile(
            id=uuid.uuid4(),
            user_id=7,
            executive_summary="Exec",
            leadership_style_and_patterns={},
            stakeholder_map={},
            version=1,
        )

        prof_res = MagicMock()
        prof_res.scalar_one_or_none.return_value = profile
        goal_missing_res = MagicMock()
        goal_missing_res.scalar_one_or_none.return_value = None
        goal_found_after_conflict = MagicMock()
        goal_found_after_conflict.scalar_one_or_none.return_value = existing_goal
        cas_res = MagicMock()
        cas_res.rowcount = 1

        mock_db = AsyncMock()
        mock_db.add = MagicMock()
        savepoint_ctx = MagicMock()
        savepoint_ctx.__aenter__ = AsyncMock(return_value=None)
        savepoint_ctx.__aexit__ = AsyncMock(return_value=False)
        mock_db.begin_nested = MagicMock(return_value=savepoint_ctx)
        mock_db.flush = AsyncMock(side_effect=[IntegrityError("dup", {}, Exception("uq"))])
        mock_db.execute = AsyncMock(
            side_effect=[prof_res, goal_missing_res, goal_found_after_conflict, cas_res]
        )

        consumers = CoachingEventConsumers(
            llm_service=MagicMock(),
            embedding_service=MagicMock(embed=AsyncMock(return_value=[0.1])),
            vector_store=MagicMock(add_vectors=AsyncMock()),
            document_service=MagicMock(),
        )
        ev = DomainEvent(
            event_type="chat.turn.completed",
            tenant_user_id=7,
            payload={
                "user_id": 7,
                "conversation_id": str(uuid.uuid4()),
                "user_message": "I am ready to delegate.",
                "assistant_response": "Great.",
                "working_state": {
                    "action_context": [
                        {
                            "underlying_action": "Delegate weekly sync",
                            "status": "attempted",
                            "readiness": "ready",
                        }
                    ]
                },
            },
        )

        with patch(
            "app.workers.coaching_workers.AsyncSessionLocal",
            return_value=_make_async_session_ctx(mock_db),
        ):
            await consumers.handle_chat_turn_completed.__wrapped__(consumers, ev)

        self.assertEqual(mock_db.execute.await_count, 4)
        mock_db.commit.assert_awaited()

    async def test_sync_process_document_rolls_back_before_marking_failed(self):
        doc_id = uuid.uuid4()
        mock_db = MagicMock()
        mock_db.commit.side_effect = [None, RuntimeError("DB failure on chunk commit"), None]
        update_query = MagicMock()
        mock_db.query.return_value.filter.return_value = update_query

        service = DocumentService.__new__(DocumentService)
        service.upload_dir = MagicMock()
        service.upload_dir.__truediv__ = MagicMock(return_value="/tmp/mock-doc.txt")
        service._extract_text = MagicMock(return_value="Some leadership guidance text.")
        service._chunk_text = MagicMock(return_value=["chunk 1"])
        service.embedding_service = MagicMock(embed_batch=AsyncMock(return_value=[[0.1]]))
        service.vector_store = MagicMock(add_vectors=AsyncMock(return_value=["vec-1"]))

        with (
            patch("app.services.document_service.SessionLocal", return_value=mock_db),
            patch("builtins.open", unittest.mock.mock_open()),
        ):
            with self.assertRaises(RuntimeError):
                await service.process_document(
                    file_content=b"Some leadership guidance text.",
                    filename="guide.txt",
                    uploaded_by="1",
                )

        mock_db.rollback.assert_called_once()

    def test_models_define_check_constraints_and_goal_uniqueness(self):
        for model_cls in (CoachSession, OutboxEvent, Document, CoachingSummary, ClientGoal):
            constraints = [c for c in model_cls.__table__.constraints if isinstance(c, CheckConstraint)]
            self.assertGreater(len(constraints), 0, f"{model_cls.__name__} missing CheckConstraint")

        uq_constraints = [c for c in ClientGoal.__table__.constraints if isinstance(c, UniqueConstraint)]
        self.assertTrue(
            any({"user_id", "title"} <= {col.name for col in uq.columns} for uq in uq_constraints),
            "ClientGoal missing UniqueConstraint on (user_id, title)",
        )


if __name__ == "__main__":
    unittest.main()
