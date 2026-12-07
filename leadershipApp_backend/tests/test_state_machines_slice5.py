import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from app.api.v1 import auth
from app.api.v1.admin.coach_command_center import update_client_goal
from app.core.events import DomainEvent
from app.models.client_goal import ClientGoal
from app.models.client_memory_profile import ClientMemoryProfile
from app.models.coach_session import CoachSession
from app.models.coaching_summary import CoachingSummary
from app.models.document import Document
from app.models.outbox_event import OutboxEvent
from app.models.password_reset_code import PasswordResetCode
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.password_reset_code_repository import PasswordResetCodeRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.schemas.coach_command import GoalUpdateRequest
from app.schemas.user import RefreshTokenRequest, VerifyResetOtpRequest
from app.workers.coaching_workers import CoachingEventConsumers


def _make_async_session_ctx(mock_db):
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=mock_db)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx


class Slice5WorkerOrderingAndRacesTests(unittest.IsolatedAsyncioTestCase):
    async def test_stale_chat_turn_completed_does_not_overwrite_newer_goal_or_profile(self):
        newer_time = datetime(2026, 12, 6, 12, 5, 0, tzinfo=timezone.utc)
        older_time = datetime(2026, 12, 6, 12, 1, 0, tzinfo=timezone.utc)

        profile = ClientMemoryProfile(
            id=uuid.uuid4(),
            user_id=7,
            executive_summary="Exec",
            leadership_style_and_patterns={
                "recent_discoveries": ["Newer discovery"],
                "last_event_timestamp": newer_time.isoformat(),
            },
            stakeholder_map={},
            version=3,
            updated_at=newer_time,
        )
        goal = ClientGoal(
            id=uuid.uuid4(),
            user_id=7,
            title="Delegate weekly sync",
            status="in_progress",
            readiness_stage="ready",
            version=4,
            evidence_log=[],
            updated_at=newer_time,
        )

        mock_db = AsyncMock()
        mock_db.add = MagicMock()
        prof_res = MagicMock()
        prof_res.scalar_one_or_none.return_value = profile
        goal_res = MagicMock()
        goal_res.scalar_one_or_none.return_value = goal
        mock_db.execute = AsyncMock(side_effect=[prof_res, goal_res])

        consumers = CoachingEventConsumers(
            llm_service=MagicMock(),
            embedding_service=MagicMock(embed=AsyncMock(return_value=[0.1])),
            vector_store=MagicMock(add_vectors=AsyncMock()),
            document_service=MagicMock(),
        )

        stale_event = DomainEvent(
            event_type="chat.turn.completed",
            tenant_user_id=7,
            timestamp=older_time.isoformat(),
            payload={
                "user_id": 7,
                "conversation_id": str(uuid.uuid4()),
                "user_message": "Maybe I should consider delegating.",
                "assistant_response": "What feels in the way?",
                "timestamp": older_time.isoformat(),
                "working_state": {
                    "primary_discovery": "Stale older discovery",
                    "action_context": [
                        {
                            "underlying_action": "Delegate weekly sync",
                            "status": "planned",
                            "readiness": "not_ready",
                        }
                    ],
                },
            },
        )

        with patch(
            "app.workers.coaching_workers.AsyncSessionLocal",
            return_value=_make_async_session_ctx(mock_db),
        ):
            await consumers.handle_chat_turn_completed.__wrapped__(consumers, stale_event)

        # Must only have queried profile + goal; no UPDATE CAS statement should run on goal
        self.assertEqual(mock_db.execute.await_count, 2)
        self.assertEqual(
            profile.leadership_style_and_patterns["recent_discoveries"],
            ["Newer discovery"],
        )
        self.assertEqual(profile.version, 3)

    async def test_coach_session_uploaded_enqueues_transcribed_in_outbox_instead_of_direct_bus(self):
        session_id = uuid.uuid4()
        session = CoachSession(
            id=session_id,
            user_id=7,
            title="Leadership sync",
            file_type="document",
            file_path_or_url="/tmp/nonexistent-session-doc.txt",
            raw_transcript="Preloaded transcript text",
            processing_status="queued",
        )
        mock_db = AsyncMock()
        mock_db.add = MagicMock()
        res = MagicMock()
        res.scalar_one_or_none.return_value = session
        mock_db.execute = AsyncMock(return_value=res)

        consumers = CoachingEventConsumers(
            llm_service=MagicMock(),
            embedding_service=MagicMock(),
            vector_store=MagicMock(),
            document_service=MagicMock(),
        )
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()

        ev = DomainEvent(
            event_type="coach.session.uploaded",
            tenant_user_id=7,
            payload={
                "session_id": str(session_id),
                "user_id": 7,
                "file_path": "/tmp/nonexistent-session-doc.txt",
                "file_type": "document",
            },
        )

        with (
            patch(
                "app.workers.coaching_workers.AsyncSessionLocal",
                return_value=_make_async_session_ctx(mock_db),
            ),
            patch("app.workers.coaching_workers.get_event_bus", return_value=mock_bus),
        ):
            await consumers.handle_coach_session_uploaded.__wrapped__(consumers, ev)

        mock_bus.publish.assert_not_awaited()
        added_outbox = [
            call.args[0]
            for call in mock_db.add.call_args_list
            if isinstance(call.args[0], OutboxEvent)
        ]
        self.assertEqual(len(added_outbox), 1)
        self.assertEqual(added_outbox[0].event_type, "coach.session.transcribed")
        self.assertEqual(session.processing_status, "extracting")

    async def test_coach_session_transcribed_aborts_completion_if_cas_rowcount_zero(self):
        session_id = uuid.uuid4()
        session = CoachSession(
            id=session_id,
            user_id=7,
            title="Leadership sync",
            file_type="document",
            processing_status="extracting",
        )
        profile = ClientMemoryProfile(
            id=uuid.uuid4(),
            user_id=7,
            executive_summary="Summary",
            leadership_style_and_patterns={},
            stakeholder_map={},
            version=1,
        )

        sel_sess_res = MagicMock()
        sel_sess_res.scalar_one_or_none.return_value = session
        cas_index_res = MagicMock()
        cas_index_res.rowcount = 1
        sel_prof_res = MagicMock()
        sel_prof_res.scalar_one_or_none.return_value = profile
        cas_complete_res = MagicMock()
        cas_complete_res.rowcount = 0  # Concurrent sweeper already re-queued session

        mock_db = AsyncMock()
        mock_db.add = MagicMock()
        mock_db.execute = AsyncMock(
            side_effect=[sel_sess_res, cas_index_res, sel_prof_res, cas_complete_res]
        )

        consumers = CoachingEventConsumers(
            llm_service=MagicMock(generate=AsyncMock(return_value='{"executive_summary": "Updated", "stakeholders": [], "leadership_patterns": [], "longitudinal_goals": []}')),
            embedding_service=MagicMock(embed_batch=AsyncMock(return_value=[[0.1]])),
            vector_store=MagicMock(add_vectors=AsyncMock()),
            document_service=MagicMock(_chunk_text=MagicMock(return_value=["chunk 1"])),
        )
        ev = DomainEvent(
            event_type="coach.session.transcribed",
            tenant_user_id=7,
            payload={
                "session_id": str(session_id),
                "user_id": 7,
                "transcript": "Client: I want to delegate more.",
                "title": "Leadership sync",
            },
        )

        with patch(
            "app.workers.coaching_workers.AsyncSessionLocal",
            return_value=_make_async_session_ctx(mock_db),
        ):
            await consumers.handle_coach_session_transcribed.__wrapped__(consumers, ev)

        # In-memory session must NOT claim completed when CAS lost (rowcount == 0)
        self.assertEqual(session.processing_status, "indexing")

    async def test_document_worker_does_not_overwrite_concurrently_deleted_document(self):
        doc_id = uuid.uuid4()
        doc = Document(
            id=doc_id,
            title="Playbook",
            filename="playbook.txt",
            file_type="txt",
            file_path="/tmp/test-doc.txt",
            uploaded_by=1,
            status="processing",
            is_active=True,
        )

        sel_res = MagicMock()
        sel_res.scalar_one_or_none.return_value = doc
        claim_res = MagicMock()
        claim_res.rowcount = 1
        final_cas_res = MagicMock()
        final_cas_res.rowcount = 0  # Concurrently deleted between start and finish!

        mock_db = AsyncMock()
        mock_db.add = MagicMock()
        mock_db.execute = AsyncMock(
            side_effect=[sel_res, claim_res, final_cas_res]
        )

        consumers = CoachingEventConsumers(
            llm_service=MagicMock(),
            embedding_service=MagicMock(embed_batch=AsyncMock(return_value=[[0.1]])),
            vector_store=MagicMock(add_vectors=AsyncMock()),
            document_service=MagicMock(_chunk_text=MagicMock(return_value=["chunk 1"])),
        )
        ev = DomainEvent(
            event_type="document.global.uploaded",
            payload={
                "document_id": str(doc_id),
                "file_path": "/tmp/test-doc.txt",
                "file_type": "txt",
            },
        )

        with (
            patch(
                "app.workers.coaching_workers.AsyncSessionLocal",
                return_value=_make_async_session_ctx(mock_db),
            ),
            patch("os.path.exists", return_value=True),
            patch("builtins.open", unittest.mock.mock_open(read_data=b"hello world")),
        ):
            await consumers.handle_document_global_uploaded.__wrapped__(consumers, ev)

        self.assertNotEqual(doc.status, "completed")


class Slice5AuthAndConsistencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_token_revoke_atomic_cas_detects_concurrent_race(self):
        repo = RefreshTokenRepository()
        stored = RefreshToken(
            id=42,
            user_id=7,
            token_hash=auth._token_hash("rt-concurrent"),
            family_id="fam-1",
            expires_at=datetime.utcnow() + timedelta(days=1),
        )
        user = User(
            id=7,
            email="person@example.com",
            full_name="Test Person",
            role="user",
            is_active=True,
            hashed_password="h",
            token_version=1,
        )

        mock_db = AsyncMock()
        cas_res = MagicMock()
        cas_res.rowcount = 0  # Lost race to concurrent request
        mock_db.execute = AsyncMock(return_value=cas_res)

        revoked = await repo.revoke(mock_db, stored)
        self.assertFalse(revoked)

        with (
            patch.object(auth.refresh_token_repo, "get_active_by_hash", new=AsyncMock(return_value=stored)),
            patch.object(auth.user_repo, "get_by_id", new=AsyncMock(return_value=user)),
            patch.object(auth.refresh_token_repo, "revoke", new=AsyncMock(return_value=False)),
            patch.object(auth.refresh_token_repo, "revoke_family", new=AsyncMock()) as revoke_family,
        ):
            with self.assertRaises(HTTPException) as ctx:
                await auth.refresh_tokens(
                    RefreshTokenRequest(refresh_token="rt-concurrent"),
                    mock_db,
                )

        self.assertEqual(ctx.exception.status_code, 401)
        revoke_family.assert_awaited_once_with(mock_db, "fam-1")
        self.assertEqual(user.token_version, 2)

    async def test_otp_mark_verified_uses_atomic_where_guard(self):
        now = datetime(2026, 12, 6, 12, 0, 0)
        repo = PasswordResetCodeRepository()
        record = PasswordResetCode(
            id=55,
            user_id=7,
            code_hash=auth._reset_code_hash(7, "123456"),
            expires_at=now + timedelta(minutes=10),
            requested_at=now,
            attempt_count=0,
        )
        mock_db = AsyncMock()
        cas_res = MagicMock()
        cas_res.rowcount = 0
        mock_db.execute = AsyncMock(return_value=cas_res)

        ok = await repo.mark_verified(mock_db, record, now)
        self.assertFalse(ok)
        self.assertIsNone(record.verified_at)

        user = User(
            id=7,
            email="person@example.com",
            full_name="Test Person",
            hashed_password="h",
            is_active=True,
            password_login_enabled=True,
        )
        with (
            patch.object(auth, "_utcnow", return_value=now),
            patch.object(auth.user_repo, "get_by_email", new=AsyncMock(return_value=user)),
            patch.object(auth.password_reset_code_repo, "get_latest_for_user", new=AsyncMock(return_value=record)),
            patch.object(auth.password_reset_code_repo, "mark_verified", new=AsyncMock(return_value=False)),
        ):
            with self.assertRaises(HTTPException) as ctx:
                await auth.verify_reset_otp(
                    VerifyResetOtpRequest(email="person@example.com", code="123456"),
                    mock_db,
                )
        self.assertEqual(ctx.exception.status_code, 400)

    async def test_goal_patch_uses_sql_cas_and_returns_409_on_rowcount_zero(self):
        admin = User(id=1, email="coach@example.com", full_name="Coach", role="admin", is_active=True)
        goal_id = uuid.uuid4()
        goal = ClientGoal(
            id=goal_id,
            user_id=10,
            title="Delegate weekly sync",
            status="committed",
            readiness_stage="preparing",
            source_type="admin_manual",
            evidence_log=[],
            version=3,
        )

        sel_res = MagicMock()
        sel_res.scalar_one_or_none.return_value = goal
        cas_res = MagicMock()
        cas_res.rowcount = 0  # Concurrent writer incremented version in DB after SELECT

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(side_effect=[sel_res, cas_res])

        with self.assertRaises(HTTPException) as ctx:
            await update_client_goal(
                user_id=10,
                goal_id=str(goal_id),
                request=GoalUpdateRequest(status="in_progress", readiness_stage="ready", expected_version=3),
                current_admin=admin,
                db=mock_db,
            )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(goal.version, 3)

    async def test_backfill_script_uses_transition_summary_status(self):
        import inspect
        from scripts import backfill_coaching_summaries

        src = inspect.getsource(backfill_coaching_summaries)
        self.assertIn("transition_summary_status", src)
        self.assertNotIn('.generation_status = "current"', src)


if __name__ == "__main__":
    unittest.main()
