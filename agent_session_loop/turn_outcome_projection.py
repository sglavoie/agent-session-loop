"""Reconcile recorded turn statuses with historical guard rejections."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from . import events

TurnIdentity = tuple[str, str, int]


def _turn_identity(payload: Mapping[str, Any]) -> TurnIdentity | None:
    run_id = payload.get("run_id")
    turn_index = payload.get("turn_index")
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        session_id = payload.get("session")
        if type(session_id) is int:
            session_id = str(session_id)
    if (
        isinstance(run_id, str)
        and run_id
        and isinstance(session_id, str)
        and session_id
        and type(turn_index) is int
    ):
        return run_id, session_id, turn_index
    return None


def rejection_reasons(
    event_records: Iterable[Mapping[str, Any]],
) -> dict[TurnIdentity, str]:
    """Index the first guard rejection for each turn in the plan's history."""
    reasons: dict[TurnIdentity, str] = {}
    for record in event_records:
        if record.get("name") != events.TURN_REJECTED_EVENT:
            continue
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            continue
        identity = _turn_identity(payload)
        if identity is None:
            continue
        raw_reason = payload.get("reason")
        reason = raw_reason.strip() if isinstance(raw_reason, str) else ""
        reasons.setdefault(
            identity, reason if reason and reason != "complete" else "rejected"
        )
    return reasons


def status_result(
    result: Mapping[str, Any], rejections: Mapping[TurnIdentity, str]
) -> str | None:
    """Project the status without changing the original artifact."""
    status = result.get("status_result")
    if not isinstance(status, str):
        return None
    if status == "complete" and rejections:
        identity = _turn_identity(result)
        if identity is not None:
            return rejections.get(identity, status)
    return status
