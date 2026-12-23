"""The short "where does this plan stand?" headline of the ``status`` text."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import events, hang_report
from .cli_defaults import program_name
from .formatting import (
    format_duration_seconds,
    format_local_timestamp,
    format_relative_age,
)
from .state_payloads import _session_label_from_payload

#: Above the runner's own 30-second heartbeat lag, so a busy turn never shows it.
_QUIET_SECONDS = 90.0


def _open_review(payload: dict[str, Any], reason: Any) -> str | None:
    """Which findings a run that ran out of repairs left open, else ``None``.

    Only for the endings that mean "the final review is not clear": any other
    pause has its own reason, which must not be replaced.
    """
    if not payload.get("review_resume"):
        return None
    # Imported here because every ``asl`` command loads this module, and the
    # review modules are too heavy for that.
    from . import review_continuation, review_transitions

    if reason not in (
        events.PAUSE_REASON_REQUIRED_CHECKS_INCOMPLETE,
        events.PAUSE_REASON_REVIEW_NOT_CLEAR,
        review_transitions.REVIEW_FINDINGS_UNRESOLVED_REASON,
    ):
        return None
    return review_continuation.exhausted_review_summary(payload["review_resume"])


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


def _turn_details(
    payload: dict[str, Any], turn: dict[str, Any], run_id: Any
) -> list[str]:
    """What the running turn is waiting for, as far as anything recorded says."""
    lines: list[str] = []
    hang = turn.get("hang_suspected")
    if isinstance(hang, dict):
        lines.append(
            f"  Possible hang since {_local(hang.get('detected_at'))}: "
            f"{hang_report.hang_cause(hang.get('reason'))}"
        )
    notice = (payload.get("mailbox") or {}).get("latest_notice")
    # A notice from an earlier turn's session says nothing about this one.
    if (
        isinstance(notice, dict)
        and notice.get("run_id") == run_id
        and str(notice.get("session_id")) == _session_label_from_payload(turn)
    ):
        lines.append(
            f"  Worker said at {_local(notice.get('created_at'))}: "
            f"{notice.get('preview')}"
        )
    return lines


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
    details: list[str] = []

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
        idle = turn.get("idle_seconds")
        quiet = (
            f", no output for {format_duration_seconds(idle)}"
            if isinstance(idle, (int, float)) and idle >= _QUIET_SECONDS
            else ""
        )
        now = (
            f"working on session {_session_label_from_payload(turn)} "
            f"(turn {turn.get('turn_index')}, {elapsed}{quiet})"
        )
        details = _turn_details(payload, turn, runner_state.get("run_id"))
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

    open_review = _open_review(payload, runner_state.get("reason"))
    if open_review is not None:
        needs = f"{open_review}; read it with `{program} review-verdict {plan}`"

    lines.append(str(payload.get("plan_title") or plan))
    lines.append(f"  {progress} · {now}")
    lines.extend(details)
    lines.append(f"  Needs you: {needs}" if needs else "  Nothing needs you.")
    return lines
