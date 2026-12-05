import unittest
import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from fastapi import HTTPException

from app.api.dependencies.auth import get_current_user, require_chat_agreement, require_current_agreement
from app.api.v1 import auth, users
from app.core.agreements import CURRENT_AGREEMENT_VERSION
from app.models.agreement_acceptance import AgreementAcceptance
from app.models.password_reset_code import PasswordResetCode
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.repositories.password_reset_code_repository import PasswordResetCodeRepository
from app.schemas.user import PasswordChangeRequest, RefreshTokenRequest, ResetPasswordRequest
from app.services.auth_service import AuthService


class Slice4OTPLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_consume_prevents_concurrent_password_reset_race(self):
        now = datetime(2026, 12, 1, 12, 0, 0)
        repo = PasswordResetCodeRepository()
        record = PasswordResetCode(
            id=99,
            user_id=7,
            code_hash=auth._reset_code_hash(7, "123456"),
            expires_at=now + timedelta(minutes=10),
            requested_at=now,
            verified_at=now,
            attempt_count=0,
        )
        mock_db = AsyncMock()
        mock_res = MagicMock()
        mock_res.rowcount = 0  # Another concurrent worker consumed it first
        mock_db.execute.return_value = mock_res

        consumed = await repo.consume(mock_db, record, now)
        self.assertFalse(consumed)

        user = User(
            id=7,
            email="person@example.com",
            full_name="Test Person",
            hashed_password="old-hash",
            is_active=True,
            password_login_enabled=True,
            token_version=1,
        )
        with (
            patch.object(auth, "_utcnow", return_value=now),
            patch.object(auth.user_repo, "get_by_email", new=AsyncMock(return_value=user)),
            patch.object(auth.password_reset_code_repo, "get_latest_for_user", new=AsyncMock(return_value=record)),
            patch.object(auth.password_reset_code_repo, "consume", new=AsyncMock(return_value=False)),
            patch.object(auth.refresh_token_repo, "revoke_all_for_user", new=AsyncMock()) as revoke_all,
        ):
            with self.assertRaises(HTTPException) as ctx:
                await auth.reset_password(
                    ResetPasswordRequest(
                        email="person@example.com",
                        code="123456",
                        new_password="new-password-123",
                    ),
                    mock_db,
                )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(user.hashed_password, "old-hash")
        self.assertEqual(user.token_version, 1)
        revoke_all.assert_not_awaited()

    async def test_password_reset_bumps_token_version_and_invalidates_active_access_jwt(self):
        now = datetime(2026, 12, 1, 12, 0, 0)
        user = User(
            id=7,
            email="person@example.com",
            full_name="Test Person",
            hashed_password="old-hash",
            is_active=True,
            password_login_enabled=True,
            token_version=1,
        )
        # Issue access token while token_version == 1
        token_v1 = AuthService().create_token(user)

        record = PasswordResetCode(
            id=100,
            user_id=7,
            code_hash=auth._reset_code_hash(7, "123456"),
            expires_at=now + timedelta(minutes=10),
            requested_at=now,
            verified_at=now,
            attempt_count=0,
        )
        mock_db = AsyncMock()
        with (
            patch.object(auth, "_utcnow", return_value=now),
            patch.object(auth.user_repo, "get_by_email", new=AsyncMock(return_value=user)),
            patch.object(auth.password_reset_code_repo, "get_latest_for_user", new=AsyncMock(return_value=record)),
            patch.object(auth.password_reset_code_repo, "consume", new=AsyncMock(return_value=True)),
            patch("app.api.v1.auth.has_password", return_value="new-hash"),
            patch.object(auth.refresh_token_repo, "revoke_all_for_user", new=AsyncMock()),
        ):
            resp = await auth.reset_password(
                ResetPasswordRequest(
                    email="person@example.com",
                    code="123456",
                    new_password="new-password-123",
                ),
                mock_db,
            )
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(user.token_version, 2)

        # Old JWT (tv=1) must now be rejected by get_current_user
        with patch("app.api.dependencies.auth.user_repo.get_by_id", new=AsyncMock(return_value=user)):
            with self.assertRaises(HTTPException) as ctx:
                await get_current_user(token=token_v1, db=mock_db)
            self.assertEqual(ctx.exception.status_code, 401)


class Slice4RefreshTokenFamilyTests(unittest.IsolatedAsyncioTestCase):
    async def test_replaying_revoked_refresh_token_revokes_entire_family(self):
        family_id = str(uuid.uuid4())
        replayed_token = RefreshToken(
            user_id=7,
            token_hash=auth._token_hash("stolen-old-refresh"),
            family_id=family_id,
            expires_at=datetime.utcnow() + timedelta(days=5),
            revoked_at=datetime.utcnow() - timedelta(minutes=2),
        )
        user = User(
            id=7,
            email="person@example.com",
            full_name="Test Person",
            role="user",
            is_active=True,
            hashed_password="hashed",
            token_version=1,
        )
        mock_db = AsyncMock()

        with (
            patch.object(auth.refresh_token_repo, "get_active_by_hash", new=AsyncMock(return_value=None)),
            patch.object(auth.refresh_token_repo, "get_by_hash", new=AsyncMock(return_value=replayed_token)),
            patch.object(auth.refresh_token_repo, "revoke_family", new=AsyncMock()) as revoke_family,
            patch.object(auth.user_repo, "get_by_id", new=AsyncMock(return_value=user)),
        ):
            with self.assertRaises(HTTPException) as ctx:
                await auth.refresh_tokens(
                    RefreshTokenRequest(refresh_token="stolen-old-refresh"),
                    mock_db,
                )

        self.assertEqual(ctx.exception.status_code, 401)
        revoke_family.assert_awaited_once_with(mock_db, family_id)
        self.assertEqual(user.token_version, 2)


class Slice4AgreementGraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_prior_acceptor_gets_grace_on_active_conversation_but_403_on_new_chat(self):
        user = User(
            id=7,
            email="person@example.com",
            full_name="Test Person",
            role="user",
            is_active=True,
            hashed_password="hashed",
            token_version=1,
        )
        prior = AgreementAcceptance(
            user_id=7,
            agreement_version="leadercoach-pilot-v0",
            source="credentials",
        )
        mock_db = AsyncMock()

        class _FakeRequest:
            def __init__(self, body: dict):
                self._body = body
                self.state = MagicMock()

            async def json(self):
                return self._body

        # Active conversation with prior agreement acceptance -> graceful warning flag, no 403
        active_req = _FakeRequest({"message": "Continue reflection", "conversation_id": str(uuid.uuid4())})
        with (
            patch("app.api.dependencies.auth.agreement_repo.get_acceptance", new=AsyncMock(return_value=None)),
            patch("app.api.dependencies.auth.agreement_repo.get_latest_acceptance", new=AsyncMock(return_value=prior)),
        ):
            returned_user = await require_chat_agreement(
                http_request=active_req,
                current_user=user,
                db=mock_db,
            )
            self.assertIs(returned_user, user)
            self.assertTrue(active_req.state.agreement_update_required)

        # New conversation without current agreement -> 403 with X-Agreement-Required header
        new_req = _FakeRequest({"message": "Start fresh"})
        with (
            patch("app.api.dependencies.auth.agreement_repo.get_acceptance", new=AsyncMock(return_value=None)),
            patch("app.api.dependencies.auth.agreement_repo.get_latest_acceptance", new=AsyncMock(return_value=prior)),
        ):
            with self.assertRaises(HTTPException) as ctx:
                await require_chat_agreement(
                    http_request=new_req,
                    current_user=user,
                    db=mock_db,
                )
            self.assertEqual(ctx.exception.status_code, 403)
            self.assertEqual(ctx.exception.headers.get("X-Agreement-Required"), CURRENT_AGREEMENT_VERSION)


if __name__ == "__main__":
    unittest.main()
