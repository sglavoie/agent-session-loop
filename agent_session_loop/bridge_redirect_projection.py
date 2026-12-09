"""Body-free redirect-journal projection for the bridge."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from . import redirect_recovery
from .bridge_protocol import _bounded_id, _bounded_int, _bounded_text

# Redirect projection
#
# Everything below reads the redirect journal and derives the same stage
# `asl control redirect-status` prints. None of it reaches
# `redirect_store_journal.read_feedback`, which is the only function that returns an
# operator's words, so a correction's text cannot enter a frame by accident:
# the bridge never holds it in the first place.
# ---------------------------------------------------------------------------


def _redirect_target(value: Any) -> dict[str, Any] | None:
    """Project one bound turn, or ``None`` where the journal recorded none."""
    if not isinstance(value, Mapping):
        return None
    return {
        "run_id": _bounded_id(value.get("run_id")),
        "session_id": _bounded_id(value.get("session_id")),
        "turn_index": _bounded_int(value.get("turn_index")),
        "harness": _bounded_id(value.get("harness")),
    }


def bound_redirect_operation(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Bound one already-projected redirect operation into a frame field.

    Takes the projection every reader of this journal shares rather than the
    journal record, so the stage a bridge client renders and the stage an
    operator reads out of ``asl control redirect-status`` are the same
    derivation of the same facts rather than two implementations of one rule.
    Only the bounds and the closed key set below are the protocol's own.
    """
    return {
        "operation_id": _bounded_id(payload["operation_id"]),
        "status": payload["status"],
        "stage": payload["stage"],
        "stage_description": _bounded_text(payload["stage_description"]),
        "journal_state": payload["journal_state"],
        "reason": _bounded_text(payload["reason"]),
        "target": _redirect_target(payload["target"]),
        "continuation": _redirect_target(payload["continuation"]),
        "continuation_recovered": bool(payload["continuation_recovered"]),
        # Digest and byte count, never the words. This pair is what lets a
        # client prove *which* correction a receipt describes without the
        # protocol ever carrying one.
        "feedback_digest": _bounded_id(payload["feedback_digest"]),
        "feedback_bytes": _bounded_int(payload["feedback_bytes"]),
        "created_at": _bounded_text(payload["created_at"]),
        "expires_at": _bounded_text(payload["expires_at"]),
    }


def _project_redirect_operations(
    payloads: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Bound a window of already-projected operations, newest last.

    The window itself is the shared service's, truncated from the *front* when
    the journal outgrows it: the oldest corrections on a long-lived plan are the
    settled ones, and an operator asking where a correction got to is asking
    about a recent one.
    """
    return [bound_redirect_operation(payload) for payload in payloads]


def _conversation_evidence(
    evidence: redirect_recovery.ConversationEvidence,
) -> dict[str, Any]:
    """Project what the conversation ledger can still say about this plan.

    Carried by both redirect reads because the two recoveries can otherwise
    contradict each other: a ledger that cannot be trusted already forces a
    fresh-conversation pause, so a correction waiting on the turn that pause
    prevented has nowhere to land, and a client that saw only the redirect half
    would report a stuck correction as the problem rather than the symptom.
    """
    return {
        "readable": evidence.readable,
        "trustworthy": evidence.trustworthy,
        "usable": evidence.usable,
        "records": evidence.records,
        "unreadable_lines": evidence.unreadable_lines,
        "detail": _bounded_text(evidence.detail),
    }
