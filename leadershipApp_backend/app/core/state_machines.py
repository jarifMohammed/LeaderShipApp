from datetime import datetime, timezone
from typing import AbstractSet, Mapping, Optional


class InvalidStateTransitionError(ValueError):
    """Raised when an entity attempts an illegal FSM state transition."""


def validate_transition(
    entity_name: str,
    current_state: Optional[str],
    target_state: str,
    allowed_transitions: Mapping[str, AbstractSet[str]],
) -> str:
    if current_state is None:
        if target_state in allowed_transitions:
            return target_state
        raise InvalidStateTransitionError(
            f"{entity_name}: unknown initial state '{target_state}'"
        )

    allowed_targets = allowed_transitions.get(current_state)
    if allowed_targets is None:
        raise InvalidStateTransitionError(
            f"{entity_name}: unrecognized current state '{current_state}'"
        )
    if target_state not in allowed_targets:
        raise InvalidStateTransitionError(
            f"{entity_name}: illegal transition '{current_state}' -> '{target_state}'"
        )
    return target_state


COACH_SESSION_TRANSITIONS: Mapping[str, AbstractSet[str]] = {
    "queued": {"transcribing", "extracting", "failed"},
    "transcribing": {"extracting", "queued", "failed"},
    "extracting": {"indexing", "queued", "failed"},
    "indexing": {"completed", "queued", "failed"},
    "completed": set(),
    "failed": {"queued"},
}

OUTBOX_EVENT_TRANSITIONS: Mapping[str, AbstractSet[str]] = {
    "pending": {"pending", "published", "failed"},
    "published": set(),
    "failed": {"pending"},
}

DOCUMENT_TRANSITIONS: Mapping[str, AbstractSet[str]] = {
    "processing": {"processing", "completed", "failed", "deleting"},
    "completed": {"deleting"},
    "failed": {"processing", "deleting"},
    "deleting": {"deleting"},
}

SUMMARY_GENERATION_TRANSITIONS: Mapping[str, AbstractSet[str]] = {
    "current": {"current", "stale"},
    "stale": {"stale", "generating", "current", "failed"},
    "generating": {"current", "stale", "failed"},
    "failed": {"stale", "generating", "current"},
}


def transition_coach_session(
    session,
    target_status: str,
    *,
    error_message: Optional[str] = None,
) -> str:
    validate_transition(
        "CoachSession",
        session.processing_status,
        target_status,
        COACH_SESSION_TRANSITIONS,
    )
    session.processing_status = target_status
    if target_status in {"transcribing", "extracting", "indexing"}:
        session.processing_heartbeat = datetime.now(timezone.utc)
    else:
        session.processing_heartbeat = None
    if target_status == "failed" and error_message is not None:
        session.error_message = error_message
    elif target_status == "queued":
        session.error_message = None
    return target_status


def transition_outbox_event(
    event,
    target_status: str,
    *,
    next_retry_at: Optional[datetime] = None,
) -> str:
    validate_transition(
        "OutboxEvent",
        event.status,
        target_status,
        OUTBOX_EVENT_TRANSITIONS,
    )
    event.status = target_status
    event.next_retry_at = next_retry_at if target_status == "pending" else None
    if target_status == "published":
        event.published_at = datetime.now(timezone.utc)
    return target_status


def transition_document_status(document, target_status: str) -> str:
    validate_transition(
        "Document",
        document.status,
        target_status,
        DOCUMENT_TRANSITIONS,
    )
    document.status = target_status
    return target_status


def transition_summary_status(summary, target_status: str) -> str:
    validate_transition(
        "CoachingSummary",
        summary.generation_status,
        target_status,
        SUMMARY_GENERATION_TRANSITIONS,
    )
    summary.generation_status = target_status
    return target_status


# ---------------------------------------------------------------------------
# ClientGoal Composite Status x Readiness Matrix
# ---------------------------------------------------------------------------

CLIENT_GOAL_STATUS_TRANSITIONS: Mapping[str, AbstractSet[str]] = {
    "exploring": {"exploring", "committed", "in_progress", "stalled"},
    "committed": {"committed", "exploring", "in_progress", "completed", "stalled"},
    "in_progress": {"in_progress", "committed", "completed", "stalled"},
    "stalled": {"stalled", "exploring", "committed", "in_progress", "completed"},
    "completed": {"completed", "in_progress"},
}

CLIENT_GOAL_VALID_READINESS_BY_STATUS: Mapping[str, AbstractSet[str]] = {
    "exploring": {"unready", "exploring", "preparing"},
    "committed": {"exploring", "preparing", "ready", "practicing"},
    "in_progress": {"preparing", "ready", "practicing"},
    "completed": {"ready", "practicing"},
    "stalled": {"unready", "exploring", "preparing", "ready"},
}

READINESS_ALIASES: Mapping[str, str] = {
    "not_ready": "unready",
    "declined": "unready",
    "unknown": "exploring",
    "preparation": "preparing",
    "action": "practicing",
}

ACTION_TO_GOAL_STATUS: Mapping[str, str] = {
    "considering": "exploring",
    "unknown": "exploring",
    "planned": "committed",
    "attempted": "in_progress",
    "ongoing": "in_progress",
    "completed": "completed",
    "abandoned": "stalled",
    "exploring": "exploring",
    "committed": "committed",
    "in_progress": "in_progress",
    "stalled": "stalled",
}


def normalize_goal_readiness(readiness_stage: Optional[str]) -> str:
    if not readiness_stage:
        return "exploring"
    normalized = readiness_stage.strip().lower()
    return READINESS_ALIASES.get(normalized, normalized)


def validate_client_goal_transition(current_status: Optional[str], target_status: str) -> str:
    return validate_transition(
        "ClientGoal",
        current_status,
        target_status,
        CLIENT_GOAL_STATUS_TRANSITIONS,
    )


def validate_client_goal_state(status: str, readiness_stage: Optional[str]) -> tuple[str, str]:
    normalized_status = (status or "").strip().lower()
    if normalized_status not in CLIENT_GOAL_VALID_READINESS_BY_STATUS:
        raise InvalidStateTransitionError(
            f"ClientGoal: invalid status '{status}'"
        )
    normalized_readiness = normalize_goal_readiness(readiness_stage)
    allowed_readiness = CLIENT_GOAL_VALID_READINESS_BY_STATUS[normalized_status]
    if normalized_readiness not in allowed_readiness:
        raise InvalidStateTransitionError(
            f"ClientGoal: illegal state combination status='{normalized_status}' with readiness_stage='{normalized_readiness}'"
        )
    return normalized_status, normalized_readiness


def map_action_context_to_goal(
    action_status: Optional[str],
    action_readiness: Optional[str],
) -> tuple[str, str]:
    goal_status = ACTION_TO_GOAL_STATUS.get((action_status or "unknown").strip().lower(), "exploring")
    goal_readiness = normalize_goal_readiness(action_readiness)
    if goal_readiness not in CLIENT_GOAL_VALID_READINESS_BY_STATUS[goal_status]:
        # Pick closest compatible readiness when AI extraction yields an incompatible pair
        if goal_status == "completed":
            goal_readiness = "practicing"
        elif goal_status == "in_progress":
            goal_readiness = "preparing"
        elif goal_status == "committed":
            goal_readiness = "preparing"
        else:
            goal_readiness = "exploring"
    return goal_status, goal_readiness


# ---------------------------------------------------------------------------
# Authoritative ICF GROW <-> CoachingStage 1-to-1 Mapping
# ---------------------------------------------------------------------------

COACHING_STAGE_TO_GROW: Mapping[str, str] = {
    "discovery": "Goal",
    "reflection": "Reality",
    "possibilities": "Options",
    "action": "Will",
}

GROW_TO_COACHING_STAGE: Mapping[str, str] = {
    grow: stage for stage, grow in COACHING_STAGE_TO_GROW.items()
}
