"""Vocabulary and result models for redirect admission.

The outcome and refusal names, the wait window, and the two value types a
producer reads back: :class:`TargetFacts` (a non-mutating read of whether a run
can take a redirect) and :class:`SubmissionOutcome` (what a submission
learned). The checks and the submit/accept protocol live in
:mod:`agent_session_loop.redirect_admission`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import control_signal, plans_payloads, redirect_store_models

#: The urgent window, and the single number both halves of it are derived from.
#: It bounds what a producer waits for an answer *and* what the runner's own
#: escalation waits before it force-stops the worker
#: (:data:`agent_session_loop.redirect_control.ESCALATION_WINDOW_SECONDS`),
#: because those are two halves of one promise: a correction reaches a stopped
#: worker within this long, or its author is told it did not. Maintained
#: separately the two could drift into a window where the producer gives up
#: before the runner escalates, which would report "uncertain" for corrections
#: that were about to land.
URGENT_WINDOW_SECONDS = 2.0

#: The longest a producer waits for the runner's answer. Short on purpose: the
#: urgent wakeup reaches a live runner in milliseconds, so a wait that has not
#: resolved by now is not slow, it is unanswered — and telling an operator
#: "uncertain, here is the id" quickly beats telling them "accepted" slowly.
ACCEPTANCE_WAIT_SECONDS = URGENT_WINDOW_SECONDS
ACCEPTANCE_POLL_INTERVAL_SECONDS = 0.05
MAX_ACCEPTANCE_WAIT_SECONDS = 30.0

Outcome = Literal["accepted", "rejected", "unavailable", "uncertain"]
OUTCOME_ACCEPTED: Outcome = "accepted"
OUTCOME_REJECTED: Outcome = "rejected"
OUTCOME_UNAVAILABLE: Outcome = "unavailable"
OUTCOME_UNCERTAIN: Outcome = "uncertain"
OUTCOMES: tuple[Outcome, ...] = (
    OUTCOME_ACCEPTED,
    OUTCOME_REJECTED,
    OUTCOME_UNAVAILABLE,
    OUTCOME_UNCERTAIN,
)

REFUSE_INVALID_PLAN = "invalid-plan"
REFUSE_NO_ACTIVE_RUN = "no-active-run"
REFUSE_RUN_PAUSED = "run-paused"
REFUSE_NO_ACTIVE_TURN = "no-active-turn"
REFUSE_STALE_TARGET = "stale-target"
REFUSE_TERMINAL_AUDIT = "terminal-audit"
REFUSE_REMOTE_OWNER = "remote-owner"
REFUSE_STALE_LOCK = "stale-lock"
REFUSE_URGENT_CHANNEL_UNAVAILABLE = "urgent-channel-unavailable"
REFUSAL_REASONS: tuple[str, ...] = (
    REFUSE_INVALID_PLAN,
    REFUSE_NO_ACTIVE_RUN,
    REFUSE_RUN_PAUSED,
    REFUSE_NO_ACTIVE_TURN,
    REFUSE_STALE_TARGET,
    REFUSE_TERMINAL_AUDIT,
    REFUSE_REMOTE_OWNER,
    REFUSE_STALE_LOCK,
    REFUSE_URGENT_CHANNEL_UNAVAILABLE,
)

#: Refusals that mean "not here, not now" rather than "never". They are
#: reported as ``unavailable`` so a caller can sensibly retry; the rest are
#: ``rejected``, which a caller should not retry unchanged.
UNAVAILABLE_REASONS: tuple[str, ...] = (
    REFUSE_URGENT_CHANNEL_UNAVAILABLE,
    REFUSE_REMOTE_OWNER,
    REFUSE_STALE_LOCK,
)

#: Session kinds whose turn is the run's own audit and may not be redirected.
TERMINAL_AUDIT_SESSION_KINDS: tuple[str, ...] = (plans_payloads.SESSION_KIND_REVIEW,)


class RedirectAdmissionError(Exception):
    """A submission that was malformed rather than merely refused.

    Separate from a refusal outcome on purpose: a refusal is a fact about the
    run, which may be different a second later, while this is a fact about the
    call, which will not be.
    """

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.details: dict[str, Any] = dict(details or {})

    def to_payload(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class TargetFacts:
    """One non-mutating read of whether a run can accept a redirect right now."""

    plan_dir: Path
    target: redirect_store_models.RedirectTarget | None = None
    session_kind: str | None = None
    run_active: bool = False
    paused: bool = False
    lock_active: bool = False
    urgent_endpoint: str | None = None
    refusal: str | None = None

    @property
    def admissible(self) -> bool:
        return self.refusal is None and self.target is not None

    def to_payload(self) -> dict[str, Any]:
        return {
            "plan_dir": str(self.plan_dir),
            "target": self.target.to_payload() if self.target is not None else None,
            "session_kind": self.session_kind,
            "run_active": self.run_active,
            "paused": self.paused,
            "lock_active": self.lock_active,
            "urgent_endpoint": self.urgent_endpoint,
            "refusal": self.refusal,
            "admissible": self.admissible,
        }


@dataclass(frozen=True)
class SubmissionOutcome:
    """What a producer learned, and the identity it can ask about later.

    ``operation_id`` is present whenever anything was persisted, including
    every outcome that is not good news. That is the point: an ``unavailable``
    or ``uncertain`` answer without an identity would leave the operator with
    no way to find out what became of their words.
    """

    outcome: Outcome
    plan_dir: Path
    reason: str | None = None
    operation_id: str | None = None
    request: redirect_store_models.RedirectRequest | None = None
    target: redirect_store_models.RedirectTarget | None = None
    delivery: control_signal.NotifyResult | None = field(default=None, repr=False)
    waited_seconds: float = 0.0

    @property
    def accepted(self) -> bool:
        return self.outcome == OUTCOME_ACCEPTED

    @property
    def persisted(self) -> bool:
        return self.operation_id is not None

    def to_payload(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "plan_dir": str(self.plan_dir),
            "reason": self.reason,
            "operation_id": self.operation_id,
            "request": self.request.to_payload() if self.request else None,
            "target": self.target.to_payload() if self.target else None,
            "delivery": self.delivery.to_payload() if self.delivery else None,
            "waited_seconds": round(self.waited_seconds, 3),
        }
