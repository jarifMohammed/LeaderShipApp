"""harden backend state machines

Revision ID: d1f9a2c4b680
Revises: b8f4e2c1a930
Create Date: 2026-12-05 05:25:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "d1f9a2c4b680"
down_revision = "b8f4e2c1a930"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "outbox_events",
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_outbox_events_next_retry_at",
        "outbox_events",
        ["next_retry_at"],
    )

    op.add_column(
        "coach_sessions",
        sa.Column("processing_heartbeat", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "coach_sessions",
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_index(
        "ix_coach_sessions_processing_heartbeat",
        "coach_sessions",
        ["processing_heartbeat"],
    )

    op.add_column(
        "client_goals",
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
    )

    op.add_column(
        "users",
        sa.Column("token_version", sa.Integer(), server_default="1", nullable=False),
    )

    op.add_column(
        "password_reset_codes",
        sa.Column("is_consumed", sa.Boolean(), server_default=sa.false(), nullable=False),
    )

    op.add_column(
        "refresh_tokens",
        sa.Column("family_id", sa.String(length=36), nullable=True),
    )
    op.create_index(
        "ix_refresh_tokens_family_id",
        "refresh_tokens",
        ["family_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_refresh_tokens_family_id", table_name="refresh_tokens")
    op.drop_column("refresh_tokens", "family_id")

    op.drop_column("password_reset_codes", "is_consumed")
    op.drop_column("users", "token_version")
    op.drop_column("client_goals", "version")

    op.drop_index("ix_coach_sessions_processing_heartbeat", table_name="coach_sessions")
    op.drop_column("coach_sessions", "attempt_count")
    op.drop_column("coach_sessions", "processing_heartbeat")

    op.drop_index("ix_outbox_events_next_retry_at", table_name="outbox_events")
    op.drop_column("outbox_events", "next_retry_at")
