"""Heartbeat-driven classification of a silent harness turn as hung."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from . import clock, process_tree, turn_execution_constants
from .turn_execution_hang_assessment import HangAssessment
from .turn_execution_hang_recovery import HangPostResultRecovery


class HangSentinel(HangPostResultRecovery):
    """Classify a silent harness turn as suspected-hung from heartbeat ticks.

    ``evaluate`` runs once per heartbeat tick and spawns ``ps`` through
    ``sample_tree``; it must never be called under ``LiveTurn._lock``. State
    and hooks live in :class:`HangSentinelState`, post-result recovery in
    :class:`HangPostResultRecovery`.
    """

    def confirm_assessment(self, assessment: HangAssessment) -> bool:
        """Atomically re-validate an assessment immediately before folding.

        Returns ``False`` when output resumed after the assessment sampled
        its activity generation — the verdict is stale and must be discarded
        wholesale. On success marks a live suspicion announced, so a
        subsequent ``note_activity`` retraction emits its paired cleared
        event strictly after the suspected event the caller is persisting
        (the caller holds the fold lock across confirm and persist).
        """
        with self._lock:
            if assessment.generation != self._activity_generation:
                return False
            if self._suspected is not None:
                self._announced = True
            return True

    def evaluate(
        self,
        *,
        idle_seconds: float,
        now: datetime,
        input_wait_active: bool = False,
    ) -> HangAssessment:
        with self._lock:
            pid = self._harness_pid
            result_seen_at = self._result_seen_at
            result_seen_monotonic = self._result_seen_monotonic
            previous = self._suspected
            generation = self._activity_generation

            if input_wait_active:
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
                return HangAssessment(
                    transition="cleared" if retracted is not None else None,
                    retracted=(dict(retracted) if retracted is not None else None),
                    generation=generation,
                    input_wait_active=True,
                )

        result_grace_hit = (
            result_seen_monotonic is not None
            and self._monotonic() - result_seen_monotonic >= self._result_grace_seconds
        )
        should_sample = pid is not None and (
            result_grace_hit
            or idle_seconds >= self._trigger_idle_seconds
            or previous is not None
        )
        tree: list[dict[str, Any]] | None = None
        tree_error: str | None = None
        if should_sample:
            assert pid is not None
            # The ps spawn happens here, outside every lock.
            tree = self._sample_tree(pid)
            if tree is None:
                tree_error = "process tree sample failed"
            else:
                # Sampling only happens while the turn is silent or suspected
                # hung, which is exactly when the post-turn sweep needs a view
                # of descendants that may since have left the process group.
                process_tree.record_process_tree(pid, tree)

        with self._lock:
            if generation != self._activity_generation:
                # note_activity ran while ps sampled; the idle reading and
                # any verdict built from it are stale — discard this tick.
                return HangAssessment(generation=generation)

            cpu_delta: float | None = None
            cpu_positive = False
            cpu_total: float | None = None
            if tree is not None:
                # Accumulated per process identity, never summed over the live
                # tree: a descendant that exits between two samples must not
                # subtract the CPU it burned, which would read as stillness.
                cpu_total, self._cpu_high_water = process_tree.accumulate_cpu_seconds(
                    tree, self._cpu_high_water
                )
                if self._last_cpu_seconds is not None:
                    cpu_delta = cpu_total - self._last_cpu_seconds
                    if cpu_delta <= self._cpu_epsilon_seconds:
                        self._zero_cpu_streak += 1
                    else:
                        self._zero_cpu_streak = 0
                        cpu_positive = True
                self._last_cpu_seconds = cpu_total
            elif should_sample:
                # A failed sample never confirms: demand a fresh consecutive
                # run of successful zero-delta samples.
                self._zero_cpu_streak = 0
                self._last_cpu_seconds = None
                self._cpu_high_water = {}

            checked_at = clock.isoformat(now)
            cpu_progress: dict[str, Any] | None = None
            if tree is not None:
                cpu_progress = {
                    "harness_pid": pid,
                    # The first successful sample has no predecessor to compare
                    # against, so progress is unknown rather than absent.
                    "progressing": cpu_positive if cpu_delta is not None else None,
                    "cpu_delta_seconds": cpu_delta,
                    "cpu_total_seconds": cpu_total,
                    "tracked_processes": len(self._cpu_high_water),
                    "sampled_processes": len(tree),
                    "confirm_samples": self._zero_cpu_streak,
                    "last_checked_at": checked_at,
                }

            # Both classes demand the same proof: a confirmed run of zero-CPU
            # samples. A received harness result is sticky, so without this the
            # suspicion re-raises on every later tick and the CPU retraction
            # below is unreachable — a worker still burning CPU behind a
            # buffering pipe reads as hung.
            confirmed = self._zero_cpu_streak >= self._confirm_samples
            reason: str | None = None
            if result_grace_hit and confirmed:
                reason = turn_execution_constants.HANG_REASON_RESULT_RECEIVED
            elif (
                pid is not None
                and idle_seconds >= self._trigger_idle_seconds
                and confirmed
            ):
                reason = turn_execution_constants.HANG_REASON_ZERO_CPU

            if reason is not None:
                block: dict[str, Any] = {
                    "reason": reason,
                    "detected_at": (
                        previous["detected_at"] if previous is not None else checked_at
                    ),
                    "idle_seconds": idle_seconds,
                    "harness_pid": pid,
                    "result_seen_at": (
                        clock.isoformat(result_seen_at)
                        if result_seen_at is not None
                        else None
                    ),
                    "confirm_samples": self._zero_cpu_streak,
                    "cpu_delta_seconds": cpu_delta,
                    "process_tree": tree,
                    "last_checked_at": checked_at,
                }
                if tree_error is not None:
                    block["process_tree_error"] = tree_error
                if previous is not None and "recovery" in previous:
                    block["recovery"] = previous["recovery"]
                self._suspected = block
                return HangAssessment(
                    suspected=dict(block),
                    transition="suspected" if previous is None else None,
                    generation=generation,
                    cpu_progress=cpu_progress,
                )
            if previous is not None and cpu_positive:
                self._suspected = None
                self._announced = False
                # The episode is over, exactly as on resumed output, so a
                # later confirmed hang earns its own recovery attempt.
                self._recovery_attempted = False
                self._input_release = None
                self._input_released_at = None
                self._root_shutdown_started = None
                self._root_shutdown_tree = ()
                self._root_shutdown_escalated = False
                retracted = dict(previous)
                retracted["cpu_delta_seconds"] = cpu_delta
                retracted["last_checked_at"] = checked_at
                return HangAssessment(
                    transition="cleared",
                    retracted=retracted,
                    generation=generation,
                    cpu_progress=cpu_progress,
                )
            if previous is not None:
                # A ps failure (or a streak broken by one) refreshes rather
                # than retracts: absence of evidence is not activity.
                refreshed = dict(previous)
                refreshed["idle_seconds"] = idle_seconds
                refreshed["confirm_samples"] = self._zero_cpu_streak
                refreshed["cpu_delta_seconds"] = cpu_delta
                refreshed["process_tree"] = tree
                refreshed["last_checked_at"] = checked_at
                refreshed.pop("process_tree_error", None)
                if tree_error is not None:
                    refreshed["process_tree_error"] = tree_error
                self._suspected = refreshed
                return HangAssessment(
                    suspected=dict(refreshed),
                    generation=generation,
                    cpu_progress=cpu_progress,
                )
            return HangAssessment(generation=generation, cpu_progress=cpu_progress)
