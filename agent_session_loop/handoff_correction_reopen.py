"""The two handoff repairs that reopen a session instead of correcting a line.

:mod:`handoff_correction` owns the bounded correction turn for a mechanically
malformed ``Files modified`` line. This sibling owns the other two repairs, which
both return a session to ``pending`` without arming a correction turn:

* **The uninspectable-handoff reopen.** :func:`_reopen_uninspectable_handoff`
  covers everything the bounded correction does not. A defect with no mechanical
  classification used to pause on a plan that still said ``complete``; here the
  pre-turn session identity is returned to ``pending`` with
  :func:`_uninspectable_handoff_note` recording the parse failure, so the pause
  reports a plan that parses again and says whether the defect is repairable.
  ``repairable`` is false once the bounded correction has already failed once.
* **The paused-status repair.** :func:`_repair_paused_handoff_status` handles the
  worker that emits a structured ``RUNNER_PAUSE`` *and* writes ``paused`` as its
  status. Only the status line is wrong, so it is returned to ``pending`` with
  :func:`_paused_handoff_status_note` and the structured pause keeps the run's
  cause. ``unknown-status`` stays the fallback for a pause naming no known reason
  and for any invalid status outside the selected session.

Both repairs only fire on the selected session's own defect, and both delegate
the session-file write to ``handoff_guards._revert_session_status_to_pending``.
The paused-status repair appends one ``session-reopened`` event. Nothing here
imports the runner; this module imports ``handoff_correction`` for the note
appender, never the other way round.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import (
    events,
    handoff_correction,
    handoff_guards,
    plans_errors,
    plans_handoff,
    plans_models,
    plans_payloads,
    plans_snapshot,
    run_inputs,
    run_persistence,
    session_verification,
    turn_execution_commit,
    turn_execution_signals,
)


def _uninspectable_handoff_note(plan_error: str) -> str:
    return (
        "the plan could not be inspected with this completed handoff in place: "
        f"{plan_error}. The status was reset to pending so the handoff can be "
        "rewritten; the session's work is already done, so repair the reported "
        "defect and change nothing else."
    )


def _reopen_uninspectable_handoff(
    *,
    plan_cache: plans_snapshot.PlanSnapshotCache,
    before: plans_models.PlanSnapshot,
    session_id: str,
    plan_error: str | None,
    correction_exhausted: bool,
) -> tuple[plans_models.PlanSnapshot | None, dict[str, Any] | None]:
    """Return a completed handoff the plan cannot be read with to pending.

    The bounded correction turn covers the ``Files modified`` shapes a worker
    can be told how to fix. Everything else used to pause on a plan still
    claiming the session is complete, which leaves nothing a relaunch could
    pick up. Resetting the pre-turn session identity to pending and recording
    the parse failure as a repair note leaves a plan that parses again and a
    session a later turn can rewrite, so the pause reports whether the defect
    is repairable rather than only that the plan would not parse.
    """
    session_path = handoff_guards._session_path_in_snapshot(before, session_id)
    if session_path is None or plan_error is None:
        return None, None
    if session_path.name not in plan_error:
        # The plan is unreadable for a reason this session's handoff does not
        # own, so reopening it repairs nothing.
        return None, None
    session_status = next(
        (item for item in before.sessions if item.id == session_id),
        None,
    )
    if session_status is None:
        return None, None
    try:
        handoff = plans_handoff.read_session_handoff(
            session_status.session, repository_registry=None
        )
    except plans_errors.PlanError:
        return None, None
    if handoff.status != "complete":
        return None, None
    evidence: dict[str, Any] = {
        **plans_payloads.session_identity_payload(session_id),
        "session_path": str(session_path),
        "plan_error": plan_error,
        "reopened": False,
        "repairable": False,
    }
    reverted = handoff_guards._revert_session_status_to_pending(
        before,
        session_id,
        failure_note=_uninspectable_handoff_note(plan_error),
        append_handoff_note=handoff_correction._append_handoff_note,
    )
    if reverted is None:
        return None, evidence
    evidence["reopened"] = reverted.reopened
    try:
        reinspected = plan_cache.get_fresh(before.plan_dir)
    except plans_errors.PlanError as error:
        evidence["reinspect_error"] = str(error)
        return None, evidence
    # A defect the bounded correction already failed to fix once is reopened
    # for the operator's benefit, not as a promise that a rerun would converge.
    evidence["repairable"] = not correction_exhausted
    return reinspected, evidence


def _paused_handoff_status_note(pause_reason: str) -> str:
    return (
        f"the runner recorded this turn's structured pause ({pause_reason}) and "
        "reset the handoff status to pending, because a session that stopped "
        "without finishing is pending; there is no paused status value. Leave "
        "the status pending and answer the pause instead."
    )


def _repair_paused_handoff_status(
    *,
    event_path: Path,
    payload: dict[str, Any],
    persistence: run_persistence._RunPersistence,
    plan_cache: plans_snapshot.PlanSnapshotCache,
    after: plans_models.PlanSnapshot,
    session_id: str,
    turn_index: int,
    runner_pause: object,
) -> tuple[plans_models.PlanSnapshot, dict[str, Any] | None]:
    """Repair the selected session's handoff when its turn paused on purpose.

    A worker that emits a structured ``RUNNER_PAUSE`` and also writes a status
    the plan vocabulary has no value for (``paused``) is judged by the generic
    invalid-status branch first, which terminates the run as ``unknown-status``
    and discards the reason the worker gave. The status line is the only thing
    wrong, so it is returned to pending here and the structured pause keeps the
    run's cause. ``unknown-status`` stays the fallback: a pause message naming
    no known reason, and any invalid status outside the selected session, are
    both left to it.
    """
    if runner_pause is None:
        return after, None
    pause_reason = turn_execution_signals.runner_pause_reason(str(runner_pause))
    if pause_reason == "runner-pause":
        return after, None
    invalid = run_inputs._invalid_status_pause(after)
    if invalid is None:
        return after, None
    sessions = invalid[2].get("sessions") or []
    if len(sessions) != 1 or sessions[0].get("id") != session_id:
        return after, None
    from_status = sessions[0].get("raw_value")
    reverted = handoff_guards._revert_session_status_to_pending(
        after,
        session_id,
        failure_note=_paused_handoff_status_note(pause_reason),
        append_handoff_note=handoff_correction._append_handoff_note,
    )
    if reverted is None:
        return after, None
    repaired = session_verification._reinspect_after_revert(
        after.plan_dir, after, reverted, plan_cache
    )
    evidence: dict[str, Any] = {
        **plans_payloads.session_identity_payload(session_id),
        "session_path": str(reverted.path),
        "from_status": from_status,
        "to_status": "pending",
        "pause_reason": pause_reason,
    }
    persistence.append_event(
        event_path,
        events.SESSION_REOPENED_EVENT,
        {
            "run_id": payload.get("run_id"),
            "turn_index": turn_index,
            **plans_payloads.session_identity_payload(session_id),
            "from_status": from_status,
            "to_status": "pending",
            "guard": "plan-status-validity",
            "reason": pause_reason,
            **turn_execution_commit.reopened_snapshot_identity(
                plans_payloads.snapshot_payload(repaired)
            ),
        },
    )
    return repaired, evidence
