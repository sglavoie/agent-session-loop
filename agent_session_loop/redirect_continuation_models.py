"""Vocabulary, acceptance records and the carried correction for redirects.

Split from ``redirect_continuation``: the constants, :class:`AcceptedRedirect`,
:class:`PendingRedirect` and the structural types the turn-scoped gate is
built against. ``redirect_continuation`` owns the gate itself.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from . import (
    clock,
    conversations,
    redirect_control,
    redirect_store_models,
)

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

#: The terminating disposition an accepted redirect gives its turn. Named here
#: rather than in ``handoff_guards`` because the fact it reports is this
#: module's: the guard only reads the record back out.
DISPOSITION_REDIRECTED = "redirected"

#: Where the turn record keeps this gate's projection.
TURN_PAYLOAD_KEY = "redirect"

#: How long the watch waits between polls of the urgent event. The event is set
#: by the redirect endpoint's reader thread the moment a submission lands, so
#: this bound is what a *missed* wakeup costs, not what an ordinary one does.
WATCH_POLL_SECONDS = 0.05

#: How long an acceptance waits for the worker pid to be bound. A submission
#: can reach the endpoint before the harness process exists; the controller
#: cannot be built without the pid it is permitted to stop, so the acceptance
#: waits for it rather than being refused for a race the operator did not lose.
WORKER_BIND_WAIT_SECONDS = 5.0

#: How long teardown waits for the escalation's report. Sized off the two waits
#: the escalation itself performs -- the descendant sample and the collection --
#: plus slack, so a report is missing here only when the escalation is wedged.
TERMINATION_REPORT_WAIT_SECONDS = (
    redirect_control.EVIDENCE_WAIT_SECONDS
    + redirect_control.COLLECTION_WAIT_SECONDS
    + 5.0
)

#: The turn had already been settled when the correction reached the gate.
REFUSE_TURN_SETTLED = "turn-already-settled"

#: No worker pid was bound in time, so there was nothing to interrupt.
REFUSE_WORKER_UNBOUND = "worker-unbound"

#: The urgent channel could not be read at all.
REFUSE_CHANNEL_UNREADABLE = "redirect-channel-unreadable"

REFUSAL_REASONS: tuple[str, ...] = (
    REFUSE_TURN_SETTLED,
    REFUSE_WORKER_UNBOUND,
    REFUSE_CHANNEL_UNREADABLE,
)


def turn_was_redirected(turn_payload: Mapping[str, Any]) -> bool:
    """Whether an accepted correction ended this turn.

    Read off the acceptance the gate recorded, never off the harness result.
    A redirect arms the same abort signal an operator ``abort-turn`` does, so
    ``result.aborted`` cannot tell the two apart -- and a worker that finished
    inside the grace window sets neither flag while still owing the operator
    the attempt their correction was promised.
    """
    record = turn_payload.get(TURN_PAYLOAD_KEY)
    if not isinstance(record, Mapping):
        return False
    accepted = record.get("accepted")
    return isinstance(accepted, Sequence) and bool(accepted)


# ---------------------------------------------------------------------------
# What an acceptance leaves behind
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class AcceptedRedirect:
    """One correction this turn was interrupted for.

    Carries the digest and the byte count rather than the feedback, for the
    reason ``redirect_store_models.RedirectRequest`` already states: they are enough to
    prove *which* correction this is in any surface, and the words themselves
    stay behind the journal's single reader.
    """

    operation_id: str
    target: redirect_store_models.RedirectTarget
    accepted_at: str
    feedback_digest: str
    feedback_bytes: int

    @classmethod
    def from_request(
        cls, request: redirect_store_models.RedirectRequest
    ) -> AcceptedRedirect:
        return cls(
            operation_id=request.operation_id,
            target=request.target,
            accepted_at=request.settled_at or clock.utc_iso_now(),
            feedback_digest=request.feedback_digest,
            feedback_bytes=request.feedback_bytes,
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "accepted_at": self.accepted_at,
            "feedback_digest": self.feedback_digest,
            "feedback_bytes": self.feedback_bytes,
            "target": self.target.to_payload(),
        }


@dataclasses.dataclass(frozen=True)
class PendingRedirect:
    """The correction the next attempt of the same session has to honour.

    ``harness`` and ``conversation_id`` are the interrupted attempt's, and they
    are pinned rather than re-decided: the correction was written against what
    that attempt was doing, and a successor that silently switched harnesses
    would either lose the conversation the operator is correcting or fail the
    resume outright.

    ``attempt`` counts redirected attempts of this session, so a second
    correction against an attempt that was itself redirected extends a lineage
    instead of starting one.
    """

    session_id: str
    harness: str | None
    conversation_id: str | None
    predecessor_turn_index: int
    attempt: int
    operation_ids: tuple[str, ...]
    feedback_digests: tuple[str, ...]
    feedback_bytes: int

    @classmethod
    def after_turn(
        cls,
        accepted: Sequence[AcceptedRedirect],
        *,
        session_id: str,
        harness: str | None,
        conversation_id: str | None,
        turn_index: int,
        previous: PendingRedirect | None = None,
    ) -> PendingRedirect | None:
        """Fold this turn's acceptances into the correction to carry forward.

        Returns ``None`` when the turn accepted nothing. A ``previous`` from the
        same session is extended rather than replaced: an operator who sent a
        second correction while the first was still being applied meant both.
        """
        if not accepted:
            return previous
        carried = (
            previous
            if previous is not None and previous.session_id == session_id
            else None
        )
        operation_ids = list(carried.operation_ids if carried is not None else ())
        digests = list(carried.feedback_digests if carried is not None else ())
        total_bytes = carried.feedback_bytes if carried is not None else 0
        for record in accepted:
            if record.operation_id in operation_ids:
                continue
            operation_ids.append(record.operation_id)
            digests.append(record.feedback_digest)
            total_bytes += record.feedback_bytes
        return cls(
            session_id=session_id,
            harness=harness,
            conversation_id=conversation_id,
            predecessor_turn_index=turn_index,
            attempt=(carried.attempt + 1) if carried is not None else 1,
            operation_ids=tuple(operation_ids),
            feedback_digests=tuple(digests),
            feedback_bytes=total_bytes,
        )

    def resumable_operation_ids(self) -> tuple[str, ...]:
        """The ids a resumed conversation may be told were interrupted.

        The journal accepts any bounded non-empty string as an operation id and
        the conversation ledger accepts a narrower charset and at most
        ``conversations.MAX_INTERRUPTED_OPERATIONS`` of them, so the two sets
        are not the same. An id the ledger would refuse is dropped here rather
        than raised: the correction it names is still carried -- the worker
        reads its words out of the journal either way -- and failing the turn
        over the shape of an identifier would spend the operator's correction on
        an exception. The full list stays in the event the run records, so what
        was narrowed is visible rather than silent.
        """
        keep: list[str] = []
        for operation_id in self.operation_ids:
            try:
                keep.append(conversations.validate_operation_id(operation_id))
            except conversations.ConversationError:
                continue
        return tuple(keep[: conversations.MAX_INTERRUPTED_OPERATIONS])

    def to_payload(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "harness": self.harness,
            "conversation_id": self.conversation_id,
            "predecessor_turn_index": self.predecessor_turn_index,
            "attempt": self.attempt,
            "operation_ids": list(self.operation_ids),
            "feedback_digests": list(self.feedback_digests),
            "feedback_bytes": self.feedback_bytes,
        }


class TurnController(Protocol):
    """The escalation, as this gate needs it.

    Declared structurally rather than as
    :class:`~agent_session_loop.redirect_control.UrgentController` itself
    because the real one kills process groups: a test that wanted to drive the
    serialization would have to either aim a `SIGKILL` at its own runner or
    accept a stand-in here. Naming the five members reached is also what pins
    how little of the controller this gate is entitled to touch -- it may not
    arm, abandon, or join one, because those are the controller's own ordering
    and taking them apart from out here would let an acceptance be reported
    with nothing counting down.
    """

    def accept(
        self,
        plan_dir: str | Path,
        operation_id: str,
        *,
        target: redirect_store_models.RedirectTarget,
        state_dir: str | Path | None = None,
    ) -> redirect_store_models.RedirectRequest: ...

    def release(self) -> None: ...

    def wait_escalated(self, timeout: float | None = None) -> bool: ...

    def require_successor_allowed(
        self,
    ) -> redirect_control.TerminationReport | None: ...

    def to_payload(self) -> dict[str, Any]: ...


ControllerFactory = Callable[[redirect_control.OwnedWorker], TurnController]
PendingReader = Callable[..., tuple[redirect_store_models.RedirectRequest, ...]]
