"""add fsm check constraints and goal uniqueness

Revision ID: e2a4b6c8d0f1
Revises: d1f9a2c4b680
Create Date: 2026-12-08 02:40:00.000000
"""

from alembic import op


revision = "e2a4b6c8d0f1"
down_revision = "d1f9a2c4b680"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Normalize any legacy readiness aliases before enforcing strict CHECK constraints
    op.execute(
        "UPDATE client_goals SET readiness_stage = 'preparing' WHERE readiness_stage = 'preparation'"
    )
    op.execute(
        "UPDATE client_goals SET readiness_stage = 'practicing' WHERE readiness_stage = 'action'"
    )
    op.execute(
        "UPDATE client_goals SET readiness_stage = 'unready' WHERE readiness_stage IN ('not_ready', 'declined')"
    )
    op.execute(
        "UPDATE client_goals SET readiness_stage = 'exploring' WHERE readiness_stage = 'unknown'"
    )

    op.create_check_constraint(
        "ck_coach_sessions_processing_status",
        "coach_sessions",
        "processing_status IN ('queued', 'transcribing', 'extracting', 'indexing', 'completed', 'failed')",
    )
    op.create_check_constraint(
        "ck_outbox_events_status",
        "outbox_events",
        "status IN ('pending', 'published', 'failed')",
    )
    op.create_check_constraint(
        "ck_documents_status",
        "documents",
        "status IN ('processing', 'completed', 'failed', 'deleting')",
    )
    op.create_check_constraint(
        "ck_coaching_summaries_generation_status",
        "coaching_summaries",
        "generation_status IN ('current', 'stale', 'generating', 'failed')",
    )
    op.create_check_constraint(
        "ck_client_goals_status",
        "client_goals",
        "status IN ('exploring', 'committed', 'in_progress', 'completed', 'stalled')",
    )
    op.create_check_constraint(
        "ck_client_goals_readiness_stage",
        "client_goals",
        "readiness_stage IS NULL OR readiness_stage IN ('unready', 'exploring', 'preparing', 'ready', 'practicing')",
    )
    op.create_unique_constraint(
        "uq_client_goals_user_title",
        "client_goals",
        ["user_id", "title"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_client_goals_user_title", "client_goals", type_="unique")
    op.drop_constraint("ck_client_goals_readiness_stage", "client_goals", type_="check")
    op.drop_constraint("ck_client_goals_status", "client_goals", type_="check")
    op.drop_constraint(
        "ck_coaching_summaries_generation_status", "coaching_summaries", type_="check"
    )
    op.drop_constraint("ck_documents_status", "documents", type_="check")
    op.drop_constraint("ck_outbox_events_status", "outbox_events", type_="check")
    op.drop_constraint("ck_coach_sessions_processing_status", "coach_sessions", type_="check")
