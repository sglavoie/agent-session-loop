"""The short "where does this plan stand?" headline of the ``status`` text."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .cli_defaults import program_name
from .formatting import (
    format_duration_seconds,
    format_local_timestamp,
    format_relative_age,
)
from .state_payloads import _session_label_from_payload


def _local(stamp: Any) -> str:
    """An ISO timestamp as local time with its age, or the value unchanged."""
    if not isinstance(stamp, str) or not stamp:
        return "unknown"
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return stamp
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return f"{format_local_timestamp(parsed)} ({format_relative_age(parsed)})"


def status_headline(payload: dict[str, Any]) -> list[str]:
    """The answer to "where does this plan stand?" in two or three lines.

    Everything below it in ``asl status`` is evidence; this is the reading of
    it: how far along the plan is, what is happening right now, and whether
    anything is waiting on a person.
    """
    sessions = payload.get("sessions") or []
    complete = sum(1 for session in sessions if session.get("status") == "complete")
    progress = f"{complete} of {len(sessions)} sessions complete"
    runner_state = payload.get("runner_state") or {}
    program = program_name()
    plan = Path(str(payload.get("plan_dir") or "")).name
    lines: list[str] = []
    needs: str | None = None

    waiting = payload.get("waiting_for_reply")
    verification = payload.get("active_verification")
    turn = payload.get("active_turn")
    if isinstance(waiting, dict):
        now = f"waiting for a reply on session {_session_label_from_payload(waiting)}"
        needs = f"answer the open question: `{program} questions {plan}`"
    elif isinstance(verification, dict):
        check_index = verification.get("current_check_index")
        position = (
            f"check {int(check_index) + 1}/{verification.get('check_count')} "
            if check_index is not None and verification.get("check_count")
            else ""
        )
        name = verification.get("current_check_name") or "starting"
        elapsed = format_duration_seconds(verification.get("elapsed_seconds"))
        now = (
            f"verifying session {_session_label_from_payload(verification)} "
            f"({position}{name}, {elapsed})"
        )
    elif isinstance(turn, dict):
        elapsed = format_duration_seconds(turn.get("elapsed_seconds"))
        now = (
            f"working on session {_session_label_from_payload(turn)} "
            f"(turn {turn.get('turn_index')}, {elapsed})"
        )
        action = turn.get("action_required")
        if isinstance(action, dict):
            needs = f"the worker reports {action.get('reason')}"
    elif runner_state.get("paused"):
        reason = runner_state.get("reason") or "unknown"
        when = _local(
            runner_state.get("paused_at") or runner_state.get("run_finished_at")
        )
        now = f"paused ({reason}) {when}"
        message = runner_state.get("pause_message")
        needs = message if isinstance(message, str) and message else "see below"
    elif runner_state.get("run_finished_at"):
        verb = "finished" if runner_state.get("ok") else "stopped"
        reason = runner_state.get("reason") or "unknown"
        now = f"{verb} ({reason}) {_local(runner_state.get('run_finished_at'))}"
    elif payload.get("next_pending") is None:
        now = "nothing left to run"
    else:
        next_pending = payload.get("next_pending_id") or payload["next_pending"]
        now = f"not running; next is session {next_pending}"

    lines.append(str(payload.get("plan_title") or plan))
    lines.append(f"  {progress} · {now}")
    lines.append(f"  Needs you: {needs}" if needs else "  Nothing needs you.")
    return lines
