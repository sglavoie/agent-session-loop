"""Hang-sentinel state and observation hooks (pid, input channel, activity)."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from . import (
    clock,
    harnesses,
    process_tree,
    turn_execution_constants,
    turn_execution_hang_settings,
)


class HangSentinelState:
    """Sentinel state and the harness observation hooks that feed it.

    Classify a silent harness turn as suspected-hung from heartbeat ticks.

    Fed by the harness observation hooks (``note_harness_pid`` /
    ``note_final_result``) and by ``note_activity`` on resumed output;
    ``evaluate`` runs once per heartbeat tick. ``evaluate`` spawns ``ps``
    through ``sample_tree`` and must never be called under
    ``LiveTurn._lock``.
    """

    def __init__(
        self,
        *,
        sample_tree: Callable[
            [int], list[dict[str, Any]] | None
        ] = process_tree.sample_process_tree,
        monotonic: Callable[[], float] = time.monotonic,
        trigger_idle_seconds: float | None = None,
        confirm_samples: int | None = None,
        cpu_epsilon_seconds: float = turn_execution_constants.HANG_CPU_EPSILON_SECONDS,
        result_grace_seconds: float | None = None,
        root_shutdown_grace_seconds: float = (
            turn_execution_constants.HANG_ROOT_SHUTDOWN_GRACE_SECONDS
        ),
    ) -> None:
        self._sample_tree = sample_tree
        self._monotonic = monotonic
        self._trigger_idle_seconds = (
            turn_execution_hang_settings._hang_trigger_idle_seconds()
            if trigger_idle_seconds is None
            else trigger_idle_seconds
        )
        self._confirm_samples = (
            turn_execution_hang_settings._hang_confirm_samples()
            if confirm_samples is None
            else confirm_samples
        )
        self._cpu_epsilon_seconds = cpu_epsilon_seconds
        self._result_grace_seconds = (
            turn_execution_hang_settings._hang_result_grace_seconds()
            if result_grace_seconds is None
            else result_grace_seconds
        )
        self._lock = threading.Lock()
        self._harness_pid: int | None = None
        self._result_seen_at: datetime | None = None
        self._result_seen_monotonic: float | None = None
        self._last_cpu_seconds: float | None = None
        self._cpu_high_water: dict[process_tree.CpuIdentity, float] = {}
        self._zero_cpu_streak = 0
        self._suspected: dict[str, Any] | None = None
        self._recovery_attempted = False
        self._root_shutdown_grace_seconds = root_shutdown_grace_seconds
        self._root_shutdown_started: float | None = None
        self._root_shutdown_tree: tuple[dict[str, Any], ...] = ()
        self._root_shutdown_escalated = False
        # The harness's input channel, when it has one ASL may close. A
        # streaming harness can hold its stdin open past a terminal result
        # (background tasks it still tracks, a message it has not answered);
        # a root left alone and idle behind that hold is asked to finish by
        # closing stdin before any signal is sent (ASI-151).
        self._input_channel: harnesses.HarnessTransport | None = None
        self._input_release: dict[str, Any] | None = None
        self._input_released_at: float | None = None
        # Bumped on every note_activity; assessments carry the generation
        # they sampled so any verdict outlived by resumed output is discarded
        # (mid-sample by evaluate, post-return by confirm_assessment).
        self._activity_generation = 0
        # True once the current episode's suspected event was confirmed for
        # persistence; only announced episodes yield a retracted block (and
        # thus a cleared event), keeping suspected/cleared pairs matched.
        self._announced = False

    def note_harness_pid(self, pid: int) -> None:
        with self._lock:
            if pid == self._harness_pid:
                return
            # A different root makes the accumulated identities another tree's:
            # the dead root's frozen CPU would inflate the total forever and
            # mask a real hang. Re-notifying the same pid changes nothing, so a
            # repeat call cannot keep resetting the streak.
            self._harness_pid = pid
            self._activity_generation += 1
            self._root_shutdown_started = None
            self._root_shutdown_tree = ()
            self._root_shutdown_escalated = False
            self._input_release = None
            self._input_released_at = None
            self._cpu_high_water = {}
            self._last_cpu_seconds = None
            self._zero_cpu_streak = 0
            self._recovery_attempted = False

    def note_input_channel(self, channel: harnesses.HarnessTransport | None) -> None:
        with self._lock:
            self._input_channel = channel

    def input_hold_reason(self) -> str | None:
        """Why the harness's stdin is still open, or ``None`` when it is not."""
        with self._lock:
            channel = self._input_channel
        if channel is None:
            return None
        with contextlib.suppress(Exception):
            return channel.input_hold_reason()
        return None

    def note_final_result(self) -> None:
        with self._lock:
            if self._result_seen_monotonic is None:
                self._result_seen_at = clock.utc_now()
                self._result_seen_monotonic = self._monotonic()

    def note_activity(self, *, request_started: bool = False) -> dict[str, Any] | None:
        """Retract suspicion on resumed output; return the retracted block.

        Returns ``None`` for an unannounced episode (its suspected event was
        never confirmed for persistence) so no orphan cleared event is
        emitted for a suspicion nobody was ever told about. ``request_started``
        also invalidates a terminal result from the prior protocol request.
        """
        with self._lock:
            self._activity_generation += 1
            if request_started:
                self._result_seen_at = None
                self._result_seen_monotonic = None
            retracted = self._suspected if self._announced else None
            self._suspected = None
            self._announced = False
            self._zero_cpu_streak = 0
            self._last_cpu_seconds = None
            self._cpu_high_water = {}
            self._recovery_attempted = False
            self._root_shutdown_started = None
            self._root_shutdown_tree = ()
            self._root_shutdown_escalated = False
            self._input_release = None
            self._input_released_at = None
            return retracted

    def note_turn_exit(self) -> dict[str, Any] | None:
        """Retract an announced suspicion when the harness process exits.

        A terminal process exit is conclusive recovery evidence even when the
        SIGTERM-unblocked harness emits no additional output chunk. A turn that
        stays alive never reaches this hook and retains its unresolved block.
        """
        with self._lock:
            retracted = self._suspected if self._announced else None
            self._suspected = None
            self._announced = False
            return dict(retracted) if retracted is not None else None
