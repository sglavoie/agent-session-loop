"""Post-result recovery of a hung harness turn (stdin release, signals)."""

from __future__ import annotations

import contextlib

from . import clock, process_tree, turn_execution_constants
from .turn_execution_hang_assessment import HangAssessment
from .turn_execution_hang_state import HangSentinelState


class HangPostResultRecovery(HangSentinelState):
    def recover_post_result(self, assessment: HangAssessment) -> HangAssessment:
        """Recover a terminal-result hang, including a root-only shutdown.

        Revalidation samples outside the sentinel lock. The generation is then
        checked again and signals are delivered while holding the lock, so
        output that resumed during the sample invalidates the assessment before
        any process can be touched. Generic idle suspicions never enter here.
        """
        block = assessment.suspected
        if (
            block is None
            or block.get("reason")
            != turn_execution_constants.HANG_REASON_RESULT_RECEIVED
        ):
            return assessment
        # Read before the lock: the channel answers under its own lock.
        hold_reason = self.input_hold_reason()
        with self._lock:
            if (
                assessment.generation != self._activity_generation
                or self._suspected is None
            ):
                return assessment
            pid = self._harness_pid
            prior_tree = tuple(block.get("process_tree") or ())
            root_only = (
                pid is not None
                and len(prior_tree) == 1
                and prior_tree[0].get("pid") == pid
            )
            force = False
            previous_recovery = block.get("recovery")
            if hold_reason is not None:
                # The harness still holds stdin open after its result. With
                # descendants alive the hold may be for them (a background
                # task still running), so nothing is reaped. With the root
                # alone and idle, closing stdin is the graceful ask to finish,
                # and it is made once before any signal (ASI-151).
                channel = self._input_channel
                if not root_only or channel is None or self._input_release:
                    return assessment
                self._input_release = {
                    "policy": turn_execution_constants.POST_RESULT_STDIN_RELEASE_POLICY,
                    "root_pid": pid,
                    "hold_reason": hold_reason,
                    "attempted_at": str(
                        block.get("last_checked_at") or clock.isoformat(clock.utc_now())
                    ),
                }
                release = self._input_release
            else:
                release = None
        if release is not None and channel is not None:
            released = False
            with contextlib.suppress(Exception):
                released = bool(channel.release_input())
            with self._lock:
                release["released"] = released
                if (
                    assessment.generation != self._activity_generation
                    or self._suspected is None
                ):
                    return HangAssessment(generation=assessment.generation)
                self._input_released_at = self._monotonic()
                recovered_block = dict(self._suspected)
                recovered_block["recovery"] = dict(release)
                self._suspected = recovered_block
                return HangAssessment(
                    suspected=dict(recovered_block),
                    transition=assessment.transition,
                    retracted=assessment.retracted,
                    generation=assessment.generation,
                    cpu_progress=assessment.cpu_progress,
                )
        with self._lock:
            if (
                assessment.generation != self._activity_generation
                or self._suspected is None
            ):
                return assessment
            if (
                self._input_released_at is not None
                and not self._root_shutdown_tree
                and self._monotonic() - self._input_released_at
                < self._root_shutdown_grace_seconds
            ):
                # stdin was just closed; give the CLI the same grace a
                # SIGTERM gets before falling back to the signal path.
                return assessment
            if self._root_shutdown_tree:
                if (
                    self._root_shutdown_started is None
                    or self._root_shutdown_escalated
                    or not root_only
                    or self._monotonic() - self._root_shutdown_started
                    < self._root_shutdown_grace_seconds
                ):
                    return assessment
                force = True
                self._root_shutdown_escalated = True
                prior_tree = self._root_shutdown_tree
            elif root_only:
                self._root_shutdown_tree = tuple(dict(row) for row in prior_tree)
            elif self._recovery_attempted:
                return assessment
            else:
                self._recovery_attempted = True
            attempted_at = str(
                block.get("last_checked_at") or clock.isoformat(clock.utc_now())
            )

        if pid is None:
            return assessment
        if root_only:
            recovery, candidates = process_tree.prepare_verified_root_recovery(
                root_pid=pid,
                prior_tree=prior_tree,
                attempted_at=attempted_at,
                force=force,
            )
        else:
            recovery, candidates = process_tree.prepare_verified_leaf_recovery(
                root_pid=pid,
                prior_tree=prior_tree,
                attempted_at=attempted_at,
            )

        with self._lock:
            if (
                assessment.generation != self._activity_generation
                or self._suspected is None
            ):
                # Output resumed while the process table was sampled. The
                # activity path already cleared the episode and re-armed a
                # future one, so this stale assessment publishes nothing.
                return HangAssessment(generation=assessment.generation)
            if root_only:
                recovery = process_tree.signal_verified_root_recovery(
                    recovery, candidates, force=force
                )
                if not force and recovery.get("signaled_pids") == [pid]:
                    self._root_shutdown_started = self._monotonic()
            else:
                recovery = process_tree.signal_verified_leaf_recovery(
                    recovery, candidates
                )
            if previous_recovery is not None:
                recovery["previous_attempt"] = previous_recovery
            recovered_block = dict(self._suspected)
            recovered_block["recovery"] = recovery
            self._suspected = recovered_block
            return HangAssessment(
                suspected=dict(recovered_block),
                transition=assessment.transition,
                retracted=assessment.retracted,
                generation=assessment.generation,
                cpu_progress=assessment.cpu_progress,
            )
