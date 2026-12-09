"""Turn-budget and session-inventory preflight findings."""

from __future__ import annotations

from .plans_models import PlanSnapshot
from .preflight_models import PreflightFinding, _finding

TURN_BUDGET_YELLOW_THRESHOLD = 25


TURN_BUDGET_DEFAULT_MAX_PENDING_SESSIONS = TURN_BUDGET_YELLOW_THRESHOLD - 1


TURNS_PER_SESSION_ESTIMATE = 3


def _turn_budget_max_pending_sessions(max_pending_sessions: int | None) -> int:
    if max_pending_sessions is None:
        return TURN_BUDGET_DEFAULT_MAX_PENDING_SESSIONS
    if max_pending_sessions <= 0:
        raise ValueError("max_pending_sessions must be a positive integer")
    return max_pending_sessions


def check_env_turn_budget(
    snapshot: PlanSnapshot,
    *,
    max_pending_sessions: int | None = None,
) -> tuple[PreflightFinding, ...]:
    """Return the turn-budget and session-inventory findings for a snapshot.

    Public because the runner re-evaluates exactly these two after review
    repairs reopen sessions: the startup gate saw the plan as authored, and
    plan growth is what invalidates them.
    """
    total = len(snapshot.sessions)
    pending = sum(1 for status in snapshot.sessions if status.status == "pending")
    pending_limit = _turn_budget_max_pending_sessions(max_pending_sessions)
    if pending == 0:
        return (
            _finding(
                "green",
                "env-turn-budget",
                "all sessions complete; no turns required",
                detail=f"total sessions: {total}",
            ),
        )
    estimated_turns = pending * TURNS_PER_SESSION_ESTIMATE
    if pending > pending_limit:
        return (
            _finding(
                "yellow",
                "env-turn-budget",
                (
                    f"{pending} pending sessions exceeds max pending sessions "
                    f"{pending_limit}; pass --max-pending-sessions to override "
                    "or chunk the plan"
                ),
                detail=(
                    f"total sessions: {total}; rough turn budget "
                    f"~{estimated_turns} ({TURNS_PER_SESSION_ESTIMATE} turns/session); "
                    f"max pending sessions {pending_limit}"
                ),
            ),
        )
    return (
        _finding(
            "green",
            "env-turn-budget",
            (
                f"{pending} session(s) pending; rough turn budget "
                f"~{estimated_turns} turns"
            ),
            detail=(
                f"total sessions: {total}; "
                f"{TURNS_PER_SESSION_ESTIMATE} turns/session estimate; "
                f"max pending sessions {pending_limit}"
            ),
        ),
    )
