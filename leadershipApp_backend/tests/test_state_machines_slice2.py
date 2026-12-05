import unittest
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.events import DomainEvent
from app.core.idempotency import EventDeduplicator
from app.core.outbox import OutboxRelay
from app.models.client_goal import ClientGoal
from app.models.coach_session import CoachSession
from app.models.coaching_summary import CoachingSummary
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.models.outbox_event import OutboxEvent


class Slice2OutboxBackoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_publish_sets_exponential_next_retry_at_and_query_filters_it(self):
        mock_db = AsyncMock()
        ev = OutboxEvent(
            id=uuid.uuid4(),
            event_type="chat.turn.completed",
            tenant_user_id=5,
            payload={"k": "v"},
            status="pending",
            retry_count=1,
            created_at=datetime.now(timezone.utc),
        )
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [ev]
        mock_db.execute.return_value = mock_result

        failing_bus = MagicMock()
        failing_bus.publish = AsyncMock(return_value=False)

        before = datetime.now(timezone.utc)
        published = await OutboxRelay.publish_pending(db=mock_db, event_bus=failing_bus, limit=10)

        self.assertEqual(published, 0)
        self.assertEqual(ev.status, "pending")
        self.assertEqual(ev.retry_count, 2)
        self.assertTrue(hasattr(ev, "next_retry_at"), "OutboxEvent must have next_retry_at column")
        self.assertIsNotNone(ev.next_retry_at)
        # 2**2 = 4 seconds exponential backoff
        self.assertGreaterEqual(ev.next_retry_at, before + timedelta(seconds=3))

        # Verify query includes next_retry_at filter
        stmt_sql = str(mock_db.execute.call_args[0][0])
        self.assertIn("next_retry_at", stmt_sql)


class Slice2IdempotencyLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_redis_in_progress_uses_short_lease_and_fenced_delete_on_error(self):
        mock_redis = MagicMock()
        mock_redis.set = AsyncMock(return_value=True)
        mock_redis.eval = AsyncMock(return_value=1)
        mock_redis.delete = AsyncMock()
        mock_redis.close = AsyncMock()
        mock_redis.aclose = AsyncMock()

        dedup = EventDeduplicator(ttl_seconds=86400, in_progress_ttl_seconds=120)
        dedup._get_redis = AsyncMock(return_value=mock_redis)

        with patch("app.core.idempotency.AsyncSessionLocal") as mock_session_cls:
            mock_session = AsyncMock()
            mock_res = MagicMock()
            mock_res.scalar_one_or_none.return_value = None
            mock_session.execute = AsyncMock(return_value=mock_res)
            mock_session_cls.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session_cls.return_value.__aexit__ = AsyncMock(return_value=False)

            with self.assertRaises(RuntimeError):
                async with dedup.acquire("ev-lease-1", "handler_a") as should_process:
                    self.assertTrue(should_process)
                    # Check SET call used short in_progress TTL and fenced value
                    set_args, set_kwargs = mock_redis.set.call_args
                    self.assertEqual(set_kwargs.get("ex"), 120)
                    self.assertTrue(set_args[1].startswith("in_progress:"))
                    raise RuntimeError("boom")

        # Cleanup on exception must use fenced Lua eval, NOT blind delete
        mock_redis.delete.assert_not_called()
        mock_redis.eval.assert_awaited_once()


class Slice2CoachSessionFSMTests(unittest.IsolatedAsyncioTestCase):
    async def test_illegal_coach_session_transition_raises(self):
        from app.core.state_machines import InvalidStateTransitionError, transition_coach_session

        session = CoachSession(
            id=uuid.uuid4(),
            user_id=1,
            title="Exec review",
            file_type="document",
            processing_status="completed",
        )
        with self.assertRaises(InvalidStateTransitionError):
            transition_coach_session(session, "transcribing")

    async def test_recover_stuck_coach_sessions_requeues_and_dead_letters(self):
        from app.workers.coaching_workers import recover_stuck_coach_sessions

        stale_time = datetime.now(timezone.utc) - timedelta(minutes=10)
        requeue_session = CoachSession(
            id=uuid.uuid4(),
            user_id=7,
            title="Stuck session",
            file_type="document",
            file_path_or_url="/tmp/a.txt",
            processing_status="transcribing",
            processing_heartbeat=stale_time,
            attempt_count=0,
        )
        exhausted_session = CoachSession(
            id=uuid.uuid4(),
            user_id=7,
            title="Poison session",
            file_type="document",
            file_path_or_url="/tmp/b.txt",
            processing_status="extracting",
            processing_heartbeat=stale_time,
            attempt_count=3,
        )

        mock_db = AsyncMock()
        mock_db.add = MagicMock()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [requeue_session, exhausted_session]
        mock_db.execute.return_value = mock_result

        recovered, failed = await recover_stuck_coach_sessions(
            mock_db, lease_timeout_seconds=300, max_attempts=3
        )

        self.assertEqual(recovered, 1)
        self.assertEqual(failed, 1)
        self.assertEqual(requeue_session.processing_status, "queued")
        self.assertEqual(requeue_session.attempt_count, 1)
        self.assertIsNone(requeue_session.processing_heartbeat)
        self.assertEqual(exhausted_session.processing_status, "failed")
        self.assertIn("lease expired", (exhausted_session.error_message or "").lower())
        # Outbox retry event enqueued for requeued session
        self.assertTrue(mock_db.add.called)
        self.assertTrue(mock_db.commit.called)


class Slice2DocumentDeletionAndSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_document_marks_inactive_before_vector_deletion(self):
        from app.services.document_service import DocumentService

        doc_id = uuid.uuid4()
        doc = Document(
            id=doc_id,
            title="Playbook",
            filename="playbook.pdf",
            file_type="pdf",
            file_path="/tmp/nonexistent-doc.pdf",
            uploaded_by=1,
            status="completed",
            is_active=True,
        )
        chunk = DocumentChunk(
            id=uuid.uuid4(),
            document_id=doc_id,
            chunk_index=0,
            content="text",
            vector_id="vec-1",
        )

        mock_db = MagicMock()
        doc_query = MagicMock()
        doc_query.filter.return_value.first.return_value = doc
        chunk_query = MagicMock()
        chunk_query.filter.return_value.all.return_value = [chunk]

        def query_side_effect(model):
            if model is Document:
                return doc_query
            if model is DocumentChunk:
                return chunk_query
            raise AssertionError(f"Unexpected model {model}")

        mock_db.query.side_effect = query_side_effect

        service = DocumentService.__new__(DocumentService)
        service.vector_store = MagicMock()
        service.vector_store.delete_vectors = AsyncMock(side_effect=RuntimeError("Qdrant down"))

        with patch("app.services.document_service.SessionLocal", return_value=mock_db):
            with self.assertRaises(RuntimeError):
                await service.delete_document(str(doc_id))

        # Even though Qdrant delete failed, document MUST already be deactivated & marked deleting
        self.assertFalse(doc.is_active)
        self.assertEqual(doc.status, "deleting")
        self.assertTrue(mock_db.commit.called)

    async def test_summary_generation_status_transitions_validate_and_recover(self):
        from app.core.state_machines import InvalidStateTransitionError, transition_summary_status
        from app.services.chat_history_service import ChatHistoryService

        summary = CoachingSummary(
            id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            user_id=1,
            generation_status="current",
        )
        transition_summary_status(summary, "stale")
        self.assertEqual(summary.generation_status, "stale")
        transition_summary_status(summary, "failed")
        self.assertEqual(summary.generation_status, "failed")
        with self.assertRaises(InvalidStateTransitionError):
            transition_summary_status(summary, "invalid_status")

        service = ChatHistoryService()
        self.assertTrue(hasattr(service, "mark_summary_failed"))


if __name__ == "__main__":
    unittest.main()
