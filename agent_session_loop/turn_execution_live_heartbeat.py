"""Heartbeat recording for a live harness turn.

:class:`HeartbeatRecorder` is the mixin ``LiveTurn`` (in
:mod:`agent_session_loop.turn_execution_live`)
inherits its heartbeat assessment, persistence and payload builders from. It
reads the attributes ``LiveTurn.__init__`` sets and follows the same lock order:
``_lock`` before ``TurnPersistence.lock``, neither held across a ``ps`` sample
or an AgentMux subprocess.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from . import (
    clock,
    events,
    process_tree,
    turn_execution_hang_sentinel,
    turn_execution_protocols,
)


class HeartbeatRecorder:
    """Records one heartbeat, folding the hang sentinel's verdict into the turn."""

    _payload: dict[str, Any]
    _event_path: Path
    _active_turn: dict[str, Any]
    _persistence: turn_execution_protocols.TurnPersistence
    _monotonic: Callable[[], float]
    _hang_sentinel: turn_execution_hang_sentinel.HangSentinel
    _input_wait_probe: Callable[[], bool] | None
    _lock: threading.Lock
    _stop: threading.Event
    _started_at: datetime
    _last_activity_monotonic: float

    def _idle_seconds(self, at: float | None = None) -> float:
        """Seconds from the last activity to ``at`` (default now), monotonically.

        Rounded and clamped exactly as :func:`clock.duration_seconds` is, so
        readers of ``idle_seconds`` see the same shape as before, and activity
        recorded after ``at`` reads as zero idle rather than negative.
        """
        reading = self._monotonic() if at is None else at
        return round(max(0.0, reading - self._last_activity_monotonic), 3)

    def _record_heartbeat(self) -> dict[str, Any]:
        now = clock.utc_now()
        now_monotonic = self._monotonic()
        # Hang-sentinel sampling spawns ps, so it stays outside ``self._lock``
        # (same discipline as the amx notify below) and is skipped once
        # ``_stop`` is set so ``stop()``/``finish()`` never wait behind ps.
        assessment: turn_execution_hang_sentinel.HangAssessment | None = None
        if not self._stop.is_set():
            with self._lock:
                idle_seconds = self._idle_seconds(now_monotonic)
            input_wait_active = False
            if self._input_wait_probe is not None:
                with contextlib.suppress(Exception):
                    input_wait_active = self._input_wait_probe()
            assessment = self._hang_sentinel.evaluate(
                idle_seconds=idle_seconds,
                now=now,
                input_wait_active=input_wait_active,
            )
            assessment = self._hang_sentinel.recover_post_result(assessment)
        stdin_hold_reason = (
            None if self._stop.is_set() else self._hang_sentinel.input_hold_reason()
        )
        hang_event: tuple[str, dict[str, Any]] | None = None
        with self._lock:
            if (
                assessment is not None
                and assessment.suspected is not None
                and not self._hang_sentinel.confirm_assessment(assessment)
            ):
                # Output resumed between evaluate() and this fold: the
                # verdict is stale. Folding it would re-add a retracted
                # block or persist suspected after a newer clear. Cleared
                # verdicts are exempt — they are the sole carrier of their
                # retraction and can never invert the event order.
                assessment = None
            heartbeat_count = int(self._active_turn.get("heartbeat_count", 0)) + 1
            heartbeat = {
                "run_id": self._active_turn["run_id"],
                "turn_index": self._active_turn["turn_index"],
                "session": self._active_turn["session"],
                "session_id": self._active_turn.get("session_id"),
                "total_sessions": self._active_turn.get("total_sessions"),
                "harness": self._active_turn.get("harness"),
                "artifact_dir": self._active_turn["artifact_dir"],
                "stdout_path": self._active_turn["stdout_path"],
                "stderr_path": self._active_turn["stderr_path"],
                "last_message_path": self._active_turn["last_message_path"],
                "result_path": self._active_turn["result_path"],
                "started_at": self._active_turn["started_at"],
                "created_at": clock.isoformat(now),
                "elapsed_seconds": clock.duration_seconds(self._started_at, now),
                "last_activity_at": self._active_turn.get("last_activity_at"),
                "last_activity_stream": self._active_turn.get("last_activity_stream"),
                "idle_seconds": self._idle_seconds(now_monotonic),
                "heartbeat_count": heartbeat_count,
            }
            if self._active_turn.get("session_number") is not None:
                heartbeat["session_number"] = self._active_turn["session_number"]
            if stdin_hold_reason is not None:
                # Why a harness that already answered still has its stdin
                # open -- the one fact that explains an idle post-result root.
                heartbeat["stdin_hold_reason"] = stdin_hold_reason
            self._active_turn["last_heartbeat_at"] = heartbeat["created_at"]
            self._active_turn["heartbeat_count"] = heartbeat_count
            self._active_turn["elapsed_seconds"] = heartbeat["elapsed_seconds"]
            self._active_turn["idle_seconds"] = heartbeat["idle_seconds"]
            if assessment is not None:
                if assessment.input_wait_active:
                    self._active_turn["input_wait_active"] = True
                    heartbeat["input_wait_active"] = True
                else:
                    self._active_turn.pop("input_wait_active", None)
                if assessment.suspected is not None:
                    self._active_turn["hang_suspected"] = assessment.suspected
                    heartbeat["hang_suspected"] = assessment.suspected
                    recovery = assessment.suspected.get("recovery")
                    if (
                        isinstance(recovery, dict)
                        and recovery.get("policy")
                        == process_tree.POST_RESULT_ROOT_RECOVERY_POLICY
                    ):
                        self._active_turn["harness_shutdown"] = {
                            "result": "recovery-attempted",
                            "recovery": recovery,
                        }
                else:
                    self._active_turn.pop("hang_suspected", None)
                    shutdown = self._active_turn.get("harness_shutdown")
                    if isinstance(shutdown, dict) and (
                        assessment.retracted is not None or assessment.input_wait_active
                    ):
                        self._active_turn["harness_shutdown"] = {
                            **shutdown,
                            "canceled_by": (
                                "input-wait"
                                if assessment.input_wait_active
                                else "cpu-progress"
                            ),
                        }
                if assessment.cpu_progress is not None:
                    self._active_turn["hang_cpu_progress"] = assessment.cpu_progress
                    heartbeat["hang_cpu_progress"] = assessment.cpu_progress
                else:
                    self._active_turn.pop("hang_cpu_progress", None)
                if assessment.transition == "suspected":
                    assert assessment.suspected is not None
                    hang_event = (
                        events.TURN_HANG_SUSPECTED_EVENT,
                        self._hang_event_payload(assessment.suspected, now),
                    )
                elif assessment.transition == "cleared":
                    assert assessment.retracted is not None
                    hang_event = (
                        events.TURN_HANG_CLEARED_EVENT,
                        self._hang_event_payload(assessment.retracted, now),
                    )
            active_turn_snapshot = dict(self._active_turn)
            with self._persistence.lock:
                self._payload["active_turn"] = active_turn_snapshot
                if hang_event is not None:
                    self._persistence.append_event(
                        self._event_path,
                        hang_event[0],
                        hang_event[1],
                    )
                self._persistence.append_event(
                    self._event_path,
                    events.TURN_HEARTBEAT_EVENT,
                    heartbeat,
                )
                self._persistence.write_state(self._payload)
        # Notify outside both locks so a slow amx subprocess can never stall
        # activity recording or state writes; skip once the turn is stopping
        # so a late heartbeat cannot outrace the turn-finished notification.
        if not self._stop.is_set():
            turn_execution_protocols.notify_turn_heartbeat(
                self._payload,
                active_turn_snapshot,
                self._persistence,
                cancelled=self._stop.is_set,
            )
            if assessment is not None and assessment.transition == "suspected":
                block = assessment.suspected
                assert block is not None
                turn_execution_protocols.notify_turn_hang_suspected(
                    self._payload,
                    active_turn_snapshot,
                    hang_reason=block["reason"],
                    hang_idle_seconds=block.get("idle_seconds"),
                    harness_pid=block.get("harness_pid"),
                    persistence=self._persistence,
                )
            elif assessment is not None and assessment.transition == "cleared":
                retracted = assessment.retracted
                assert retracted is not None
                turn_execution_protocols.notify_turn_hang_cleared(
                    self._payload,
                    active_turn_snapshot,
                    hang_reason=retracted["reason"],
                    hang_idle_seconds=retracted.get("idle_seconds"),
                    harness_pid=retracted.get("harness_pid"),
                    persistence=self._persistence,
                )
        return heartbeat

    def _hang_event_payload(
        self,
        block: dict[str, Any],
        now: datetime,
    ) -> dict[str, Any]:
        """Build a hang lifecycle event payload; call under ``self._lock``.

        ``idle_seconds`` is the turn's current idle reading (0.0 on the
        activity-retraction path), distinct from the possibly-stale value
        inside ``block``, so cleared-event consumers can replace a pre-clear
        idle sample instead of acting on it.
        """
        payload = {
            "run_id": self._active_turn["run_id"],
            "turn_index": self._active_turn["turn_index"],
            "session": self._active_turn["session"],
            "session_id": self._active_turn.get("session_id"),
            "total_sessions": self._active_turn.get("total_sessions"),
            "harness": self._active_turn.get("harness"),
            "artifact_dir": self._active_turn["artifact_dir"],
            "stdout_path": self._active_turn["stdout_path"],
            "stderr_path": self._active_turn["stderr_path"],
            "last_message_path": self._active_turn["last_message_path"],
            "result_path": self._active_turn["result_path"],
            "created_at": clock.isoformat(now),
            "idle_seconds": self._active_turn.get("idle_seconds"),
            "hang_suspected": dict(block),
        }
        cpu_progress = self._active_turn.get("hang_cpu_progress")
        if cpu_progress is not None:
            payload["hang_cpu_progress"] = dict(cpu_progress)
        if self._active_turn.get("session_number") is not None:
            payload["session_number"] = self._active_turn["session_number"]
        return payload

    def _action_required_payload(
        self,
        signal: dict[str, Any],
        now: datetime,
    ) -> dict[str, Any]:
        return {
            "run_id": self._active_turn["run_id"],
            "turn_index": self._active_turn["turn_index"],
            "session": self._active_turn["session"],
            "session_id": self._active_turn.get("session_id"),
            "total_sessions": self._active_turn.get("total_sessions"),
            "harness": self._active_turn.get("harness"),
            "artifact_dir": self._active_turn["artifact_dir"],
            "stdout_path": self._active_turn["stdout_path"],
            "stderr_path": self._active_turn["stderr_path"],
            "last_message_path": self._active_turn["last_message_path"],
            "result_path": self._active_turn["result_path"],
            "created_at": clock.isoformat(now),
            "reason": signal["reason"],
            "message": signal["message"],
            "source": signal["source"],
            "matched": signal["matched"],
        } | (
            {"session_number": self._active_turn["session_number"]}
            if self._active_turn.get("session_number") is not None
            else {}
        )
