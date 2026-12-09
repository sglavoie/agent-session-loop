"""Shared live state, payload builders and notifier for a verification run."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from . import (
    clock,
    plans_payloads,
    run_agent_mux_notify,
    run_persistence,
    run_reporting,
)

#: How often a running `Verify` recipe stamps liveness onto ``state.json`` and
#: the event log. A whole test suite can legitimately run for minutes without
#: producing a single check transition, so the cadence is what separates a slow
#: recipe from a stalled one.
VERIFICATION_HEARTBEAT_INTERVAL_SECONDS = 30.0


class _LiveVerificationState:
    """Fields and read-only payload helpers behind :class:`_LiveVerification`."""

    def __init__(
        self,
        *,
        event_path: Path,
        payload: dict[str, Any],
        progress: run_reporting._ProgressReporter,
        persistence: run_persistence._RunPersistence,
        run_id: str | None,
        turn_index: int | None,
        session_id: str,
        session_label: str,
        total_sessions: int | None,
        check_count: int,
        check_names: tuple[str, ...],
        check_kinds: tuple[str, ...],
        check_repos: tuple[str | None, ...] = (),
        parallel: bool = False,
        heartbeat_interval: float = VERIFICATION_HEARTBEAT_INTERVAL_SECONDS,
        review_verification_id: str | None = None,
    ) -> None:
        self._event_path = event_path
        self._payload = payload
        self._progress = progress
        self._persistence = persistence
        self._run_id = run_id
        self._turn_index = turn_index
        self._review_verification_id = review_verification_id
        self._session_id = session_id
        self._session_label = session_label
        self._total_sessions = total_sessions
        self._check_count = check_count
        self._check_names = check_names
        self._check_kinds = check_kinds
        self._check_repos = check_repos if check_repos else (None,) * check_count
        self._parallel = parallel
        self._heartbeat_interval = heartbeat_interval
        self._lock = threading.Lock()
        # Ordering lock for progress output only. Kept distinct from ``_lock``
        # so a slow stderr pipe can never stall a worker callback's state
        # mutation and event append under a parallel recipe.
        self._progress_lock = threading.Lock()
        self._stop = threading.Event()
        self._finished = False
        self._thread: threading.Thread | None = None
        self._started_at: datetime | None = None
        self._check_started_at: datetime | None = None
        self._current_check_index: int | None = None
        self._current_check_name: str | None = None
        self._current_check_kind: str | None = None
        # index -> (name, kind, started_at) for every check that has started
        # and not yet finished; under a parallel recipe more than one is live
        # at a time and the display slot is drawn from this set.
        self._active_checks: dict[int, tuple[str, str, datetime]] = {}
        self._heartbeat_count = 0
        self._last_heartbeat_at: datetime | None = None

    def _emit_progress_unless_finished(
        self,
        emit: Callable[[dict[str, Any]], None],
        payload: dict[str, Any],
    ) -> None:
        """Write progress only while verification is still live.

        ``finish`` claims ``_finished`` before it takes this same lock for the
        terminal message, so a callback either writes ahead of that message or
        is dropped; no check progress can land behind it.
        """
        with self._progress_lock:
            if self._finished:
                return
            emit(payload)

    def _display_most_recent_active_check(self) -> None:
        index = next(reversed(self._active_checks))
        name, kind, started_at = self._active_checks[index]
        self._current_check_index = index
        self._current_check_name = name
        self._current_check_kind = kind
        self._check_started_at = started_at

    def _identity_payload(self) -> dict[str, Any]:
        identity: dict[str, Any] = {
            "run_id": self._run_id,
            "turn_index": self._turn_index,
            "session": plans_payloads.session_compat_value(self._session_id),
            "session_id": self._session_id,
            "total_sessions": self._total_sessions,
        }
        if self._review_verification_id is not None:
            identity["review_verification_id"] = self._review_verification_id
        return identity

    def _state_payload(self, *, now: datetime | None = None) -> dict[str, Any]:
        moment = clock.utc_now() if now is None else now
        elapsed = (
            clock.duration_seconds(self._started_at, moment)
            if self._started_at is not None
            else 0.0
        )
        check_elapsed = (
            clock.duration_seconds(self._check_started_at, moment)
            if self._check_started_at is not None
            else None
        )
        active_state = self._identity_payload()
        active_state.update(
            {
                "check_count": self._check_count,
                "check_names": list(self._check_names),
                "check_kinds": list(self._check_kinds),
                "check_repos": list(self._check_repos),
                "started_at": (
                    clock.isoformat(self._started_at)
                    if self._started_at is not None
                    else None
                ),
                "current_check_index": self._current_check_index,
                "current_check_name": self._current_check_name,
                "current_check_kind": self._current_check_kind,
                "current_check_started_at": (
                    clock.isoformat(self._check_started_at)
                    if self._check_started_at is not None
                    else None
                ),
                "elapsed_seconds": elapsed,
                "check_elapsed_seconds": check_elapsed,
                "heartbeat_count": self._heartbeat_count,
                "last_heartbeat_at": (
                    clock.isoformat(self._last_heartbeat_at)
                    if self._last_heartbeat_at is not None
                    else None
                ),
            }
        )
        return active_state

    def _notify_agent_mux(
        self,
        event_name: str,
        reason: str,
        extra: dict[str, Any],
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        # Looked up on the module per call rather than bound at definition, so
        # a patched loop notifier is still the one this phase announces to.
        identity = self._identity_payload()
        identity.pop("review_verification_id", None)
        run_agent_mux_notify._notify_agent_mux_loop(
            event_name,
            self._payload,
            reason=reason,
            extra=identity | extra,
            persistence=self._persistence,
            cancelled=cancelled,
        )
