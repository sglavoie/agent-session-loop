"""The run's AgentMux notify seam: every lifecycle announcement the loop emits.

:mod:`agent_session_loop.run_persistence` owns the run's lock and its durable
records; this module owns the ``_notify_agent_mux_loop*`` entry points the loop
announces its lifecycle through, the sequence allocation that keeps those
announcements ordered, and :class:`_AgentMuxWaitNotifier`, which binds a
coordination wait's lifecycle to this run's projection.

Nothing here imports the runner. Transport, payload shape, and outcome
recording for notifications belong to
:mod:`agent_session_loop.agent_mux_delivery`, which types the persistence
handle structurally as
:class:`~agent_session_loop.agent_mux_delivery.StatePersistence`; that is what
lets the turn boundary emit through exactly the same seam the loop does
without either side importing the other.

Notification is never a run dependency. Every ``_notify_agent_mux_loop*`` path
is fail-open: delivery errors are contained in ``agent_mux_delivery`` and
returned as an outcome rather than raised, so no announcement can end a run --
or end a wait a supervisor is still answering. Sequence allocation happens at
the ``_RunPersistence`` lock seam, and the notification transport spawns its
process outside that lock.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from . import agent_mux_delivery
from .run_persistence import _RunPersistence

#: Source recorded on the run's terminal AgentMux notification. Identical to
#: the run-wide source today; kept separate so a daemon-side split of the
#: finish record from the rest never has to rename the live constant.
AGENT_MUX_FINISH_SOURCE = agent_mux_delivery.SOURCE

#: How much of a supervisor's question text a wait-start notification carries.
#: The preview is a locator, not the question: the mailbox holds the text.
AGENT_MUX_QUESTION_PREVIEW_CHARS = 160

#: Timeout for the terminal notification specifically. Identical to the
#: run-wide timeout today, and separate for the same reason as the source
#: above: the finish record is the one a run can never retry.
AGENT_MUX_FINISH_NOTIFY_TIMEOUT_SECONDS = agent_mux_delivery.NOTIFY_TIMEOUT_SECONDS


def _agent_mux_loop_payload(
    payload: dict[str, Any],
    *,
    reason: str,
    active_turn: dict[str, Any] | None = None,
    event_name: str | None = None,
    sequence: int | None = None,
    emitted_at: datetime | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return agent_mux_delivery.build_loop_payload(
        payload,
        reason=reason,
        active_turn=active_turn,
        event_name=event_name,
        sequence=sequence,
        emitted_at=emitted_at,
        extra=extra,
    )


def _agent_mux_notify_timeout() -> float:
    """Return the amx notification timeout in seconds.

    ``ASL_AGENT_MUX_NOTIFY_TIMEOUT_SECONDS`` overrides the default when it
    parses as a finite positive float; anything else fails safe onto
    ``agent_mux_delivery.NOTIFY_TIMEOUT_SECONDS`` so a bad override can never
    hang or break notifications.
    """
    return agent_mux_delivery.notify_timeout()


def _agent_mux_notify_enabled() -> bool:
    """Return whether AgentMux notification is enabled.

    ``ASL_AGENT_MUX_NOTIFY`` accepts ``auto`` (default) or ``off``; only an
    explicit ``off`` (case-insensitive) disables notification. Any other
    value behaves as ``auto`` so a typo can never silently kill delivery.
    """
    return agent_mux_delivery.notify_enabled()


def _allocate_agent_mux_sequence(
    payload: dict[str, Any],
    persistence: _RunPersistence,
) -> int:
    """Allocate the next per-run AgentMux sequence and persist it.

    Allocation happens at the ``_RunPersistence`` lock seam so the counter in
    ``state.json`` stays monotonic across every producer thread.
    """
    return agent_mux_delivery.allocate_sequence(payload, persistence)


def _notify_agent_mux_loop(
    event_name: str,
    payload: dict[str, Any],
    *,
    reason: str,
    active_turn: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
    persistence: _RunPersistence | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> None:
    """Emit one run-lifecycle notification for this loop's payload.

    Sequence allocation, outcome recording and transport live in
    ``agent_mux_delivery`` so the turn boundary emits through exactly the
    same seam this loop does.
    """
    agent_mux_delivery.notify_loop(
        event_name,
        payload,
        reason=reason,
        active_turn=active_turn,
        extra=extra,
        persistence=persistence,
        cancelled=cancelled,
    )


def _notify_agent_mux_loop_started(
    payload: dict[str, Any],
    persistence: _RunPersistence | None = None,
) -> None:
    _notify_agent_mux_loop(
        agent_mux_delivery.START_EVENT,
        payload,
        reason=agent_mux_delivery.START_REASON,
        persistence=persistence,
    )


def _question_preview(text: str | None) -> str | None:
    """Collapse question text into one bounded line for notification payloads."""
    if text is None:
        return None
    collapsed = " ".join(text.split())
    if not collapsed:
        return None
    return collapsed[:AGENT_MUX_QUESTION_PREVIEW_CHARS]


def _notify_agent_mux_loop_wait_started(
    payload: dict[str, Any],
    *,
    question_id: str,
    question_text: str | None,
    persistence: _RunPersistence | None = None,
) -> None:
    _notify_agent_mux_loop(
        agent_mux_delivery.WAIT_START_EVENT,
        payload,
        reason=agent_mux_delivery.WAIT_START_REASON,
        extra={
            "question_id": question_id,
            "question_preview": _question_preview(question_text),
        },
        persistence=persistence,
    )


def _notify_agent_mux_loop_wait_ended(
    payload: dict[str, Any],
    *,
    question_id: str,
    wait_reason: str,
    closure_id: str | None = None,
    persistence: _RunPersistence | None = None,
) -> None:
    _notify_agent_mux_loop(
        agent_mux_delivery.WAIT_END_EVENT,
        payload,
        reason=agent_mux_delivery.WAIT_END_REASON,
        extra={
            "question_id": question_id,
            "wait_reason": wait_reason,
            "delivery_state": ("consumed" if closure_id is not None else "unconsumed"),
            "closure_consumed": closure_id is not None,
            **({"closure_id": closure_id} if closure_id is not None else {}),
        },
        persistence=persistence,
    )


@dataclass(frozen=True)
class _AgentMuxWaitNotifier:
    """Bind a live wait's lifecycle to this run's AgentMux projection.

    The coordination boundary announces a wait through
    :class:`run_coordination_seams.WaitNotifier` rather than reaching for the
    projection itself, because who hears about a wait is a runner concern and
    the delivery seam is already fail-open here: ``_notify_agent_mux_loop``
    swallows its own errors, so neither call can end a wait a supervisor is
    still answering.
    """

    payload: dict[str, Any]
    persistence: _RunPersistence

    def wait_started(self, *, question_id: str, question_text: str | None) -> None:
        _notify_agent_mux_loop_wait_started(
            self.payload,
            question_id=question_id,
            question_text=question_text,
            persistence=self.persistence,
        )

    def wait_ended(
        self, *, question_id: str, wait_reason: str, closure_id: str | None
    ) -> None:
        _notify_agent_mux_loop_wait_ended(
            self.payload,
            question_id=question_id,
            wait_reason=wait_reason,
            closure_id=closure_id,
            persistence=self.persistence,
        )


def _notify_agent_mux_loop_paused(
    payload: dict[str, Any],
    persistence: _RunPersistence | None = None,
) -> None:
    _notify_agent_mux_loop(
        agent_mux_delivery.PAUSE_EVENT,
        payload,
        reason=agent_mux_delivery.PAUSE_REASON,
        extra={
            "pause_reason": payload.get("pause_reason"),
            "pause_message": payload.get("pause_message"),
        },
        persistence=persistence,
    )


def _notify_agent_mux_loop_finished(
    payload: dict[str, Any],
    persistence: _RunPersistence | None = None,
) -> None:
    _notify_agent_mux_loop(
        agent_mux_delivery.FINISH_EVENT,
        payload,
        reason=agent_mux_delivery.FINISH_REASON,
        persistence=persistence,
    )
