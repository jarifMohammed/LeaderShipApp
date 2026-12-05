import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import HTTPException

from app.api.v1.admin.coach_command_center import update_client_goal
from app.models.client_goal import ClientGoal
from app.models.user import User
from app.schemas.coach_command import GoalCreateRequest, GoalUpdateRequest
from app.schemas.coaching import CoachingWorkingState
from app.services.coaching_memory_service import CoachingMemoryService
from app.workflows.chat_workflow import WorkflowNodes


class Slice3ClientGoalMatrixTests(unittest.IsolatedAsyncioTestCase):
    async def test_illegal_goal_status_readiness_combination_is_rejected(self):
        from app.core.state_machines import (
            InvalidStateTransitionError,
            validate_client_goal_state,
            validate_client_goal_transition,
        )

        with self.assertRaises(InvalidStateTransitionError):
            validate_client_goal_state("completed", "unready")

        with self.assertRaises(InvalidStateTransitionError):
            validate_client_goal_state("in_progress", "unready")

        with self.assertRaises(InvalidStateTransitionError):
            validate_client_goal_transition("completed", "exploring")

        # Valid combinations & legacy coach synonyms pass
        s, r = validate_client_goal_state("committed", "preparation")
        self.assertEqual((s, r), ("committed", "preparing"))

        with self.assertRaises(ValueError):
            GoalCreateRequest(
                title="Run Q4 board review",
                status="completed",
                readiness_stage="unready",
            )

    async def test_goal_patch_enforces_optimistic_version_and_matrix(self):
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

        mock_db = AsyncMock()
        mock_res = MagicMock()
        mock_res.scalar_one_or_none.return_value = goal
        mock_db.execute.return_value = mock_res

        # Stale expected_version -> 409 Conflict
        with self.assertRaises(HTTPException) as conflict_ctx:
            await update_client_goal(
                user_id=10,
                goal_id=str(goal_id),
                request=GoalUpdateRequest(status="in_progress", expected_version=2),
                current_admin=admin,
                db=mock_db,
            )
        self.assertEqual(conflict_ctx.exception.status_code, 409)

        # Illegal state combo -> 422
        with self.assertRaises(HTTPException) as bad_state_ctx:
            await update_client_goal(
                user_id=10,
                goal_id=str(goal_id),
                request=GoalUpdateRequest(status="completed", readiness_stage="unready", expected_version=3),
                current_admin=admin,
                db=mock_db,
            )
        self.assertEqual(bad_state_ctx.exception.status_code, 422)

        # Valid update with matching version increments version
        resp = await update_client_goal(
            user_id=10,
            goal_id=str(goal_id),
            request=GoalUpdateRequest(status="in_progress", readiness_stage="ready", expected_version=3),
            current_admin=admin,
            db=mock_db,
        )
        self.assertEqual(resp.status, "in_progress")
        self.assertEqual(resp.readiness_stage, "ready")
        self.assertEqual(resp.version, 4)
        self.assertEqual(goal.version, 4)


class Slice3GROWUnificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_assess_coaching_move_keeps_coaching_stage_and_grow_stage_in_sync(self):
        from app.core.state_machines import COACHING_STAGE_TO_GROW

        nodes = WorkflowNodes.__new__(WorkflowNodes)
        # Reflection stage with rich facts/observations -> enforced stage is reflection, GROW must be Reality
        state = {
            "message": "What options might work?",
            "working_state": CoachingWorkingState(
                current_concern="Alignment with VP of Engineering",
                reported_facts=["We disagreed on roadmap ownership."],
                observations=["Noticeable tension in syncs."],
                coaching_stage="reflection",
                next_coaching_move="clarify",
            ).model_dump(),
            "metadata": {},
        }
        result = await nodes.assess_coaching_move(state)
        enforced = result["metadata"]["coaching_stage"]
        self.assertEqual(
            result["metadata"]["socratic_coaching_stage"],
            COACHING_STAGE_TO_GROW[enforced],
            "coaching_stage and socratic_coaching_stage must never diverge",
        )
        self.assertEqual(
            result["decision_trace"]["socratic_coaching_stage"],
            COACHING_STAGE_TO_GROW[enforced],
        )

    def test_conservative_state_preserves_non_action_stage_without_thrashing_to_discovery(self):
        reflection_state = CoachingWorkingState(
            current_concern="Board communication",
            reported_facts=["Missed Q3 target"],
            coaching_stage="reflection",
            next_coaching_move="reflect",
        )
        fallback = CoachingMemoryService.conservative_state(reflection_state, "Let's unpack that")
        self.assertEqual(fallback.coaching_stage, "reflection")

        possibilities_state = CoachingWorkingState(
            current_concern="Board communication",
            reported_facts=["Missed Q3 target"],
            coaching_stage="possibilities",
            next_coaching_move="support_choice",
        )
        fallback_p = CoachingMemoryService.conservative_state(possibilities_state, "Maybe option B")
        self.assertEqual(fallback_p.coaching_stage, "possibilities")


if __name__ == "__main__":
    unittest.main()
