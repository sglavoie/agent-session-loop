"""Agent Mux notification delivery degradation and lifecycle phases.

Split from tests/test_asl_control.py."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    agent_mux_delivery,
    run_agent_mux_notify,
    run_persistence,
    turn_execution_protocols,
)
from tests.asl_control_agent_mux_support import AgentMuxNotificationIntegrationTestsBase
from tests.support import (
    read_jsonl,
)


class AgentMuxNotificationIntegrationTestsPart2(
    AgentMuxNotificationIntegrationTestsBase
):
    def test_ended_runtime_disables_delivery_for_this_run_and_surfaces_degradation(
        self,
    ) -> None:
        for reason in ("runtime_session_ended", "missing_runtime_session"):
            with self.subTest(reason=reason):
                self.assert_run_delivery_degraded(reason)

    def assert_run_delivery_degraded(self, reason: str) -> None:
        failure = subprocess.CompletedProcess(
            ["/opt/amx"],
            2,
            stdout=json.dumps(
                {
                    "status": "permanent_failure",
                    "retryable": False,
                    "reason": reason,
                }
            ),
            stderr="",
        )
        with tempfile.TemporaryDirectory() as tmp:
            payload = self.finish_payload(Path(tmp))
            payload["events_path"] = str(Path(tmp) / "events.jsonl")
            persistence = run_persistence._RunPersistence()
            with (
                mock.patch.object(
                    agent_mux_delivery.shutil, "which", return_value="/opt/amx"
                ),
                mock.patch.object(
                    agent_mux_delivery.subprocess, "run", return_value=failure
                ) as run,
            ):
                for _ in range(3):
                    run_agent_mux_notify._notify_agent_mux_loop_started(
                        payload, persistence
                    )
                self.assertEqual(1, run.call_count)
                self.assertEqual(1, payload["agent_mux_sequence"])
                payload["run_id"] = "new-run"
                run_agent_mux_notify._notify_agent_mux_loop_started(
                    payload, persistence
                )
                self.assertEqual(2, run.call_count)
            self.assertEqual("new-run", payload["agent_mux_degradation"]["run_id"])
            self.assertEqual(reason, payload["agent_mux_degradation"]["reason"])
            records = read_jsonl(Path(payload["events_path"]))
            self.assertEqual(2, sum(r["name"] == "agent_mux_degraded" for r in records))

    def test_lifecycle_notifications_carry_phase_sequence_and_identity(
        self,
    ) -> None:
        completed = self.accepted_delivery()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            payload = self.finish_payload(tmp_dir)
            payload["run_finished_at"] = None
            payload["agent_mux_sequence"] = 0
            payload["pause_reason"] = "verify-failed"
            payload["pause_message"] = "check exploded"
            persistence = run_persistence._RunPersistence()
            active_turn = {
                "harness": "claude",
                "turn_index": 1,
                "session": 1,
                "session_id": "1",
                "total_sessions": 2,
                "artifact_dir": str(tmp_dir / "turn"),
                "stdout_path": str(tmp_dir / "stdout.log"),
                "stderr_path": str(tmp_dir / "stderr.log"),
                "last_message_path": str(tmp_dir / "last-message.txt"),
                "result_path": str(tmp_dir / "result.json"),
                "started_at": "2026-06-11T12:01:00Z",
                "heartbeat_count": 3,
                "last_activity_at": "2026-06-11T12:01:30Z",
            }

            with (
                mock.patch.object(
                    agent_mux_delivery.shutil, "which", return_value="/opt/amx"
                ),
                mock.patch.object(
                    agent_mux_delivery.subprocess, "run", return_value=completed
                ) as run,
            ):
                run_agent_mux_notify._notify_agent_mux_loop_started(
                    payload, persistence
                )
                turn_execution_protocols.notify_turn_started(
                    payload, active_turn, persistence
                )
                turn_execution_protocols.notify_turn_heartbeat(
                    payload, active_turn, persistence
                )
                turn_execution_protocols.notify_turn_finished(
                    payload, active_turn, persistence
                )
                run_agent_mux_notify._notify_agent_mux_loop_paused(payload, persistence)
                run_agent_mux_notify._notify_agent_mux_loop_finished(
                    payload, persistence
                )

            events_seen = [call.args[0][-1] for call in run.call_args_list]
            self.assertEqual(
                [
                    "AgentSessionLoopStarted",
                    "AgentSessionLoopTurnStarted",
                    "AgentSessionLoopTurnHeartbeat",
                    "AgentSessionLoopTurnFinished",
                    "AgentSessionLoopPaused",
                    "AgentSessionLoopFinished",
                ],
                events_seen,
            )
            hook_payloads = [
                json.loads(call.kwargs["input"]) for call in run.call_args_list
            ]
            self.assertEqual(
                ["between", "turn", "turn", "between", "paused", "finished"],
                [hook_payload["phase"] for hook_payload in hook_payloads],
            )
            # The persisted per-run counter is monotonic across every event
            # and both ordering fields are string-encoded for the daemon.
            self.assertEqual(
                [str(index) for index in range(1, 7)],
                [hook_payload["source_sequence"] for hook_payload in hook_payloads],
            )
            self.assertEqual(
                [f"run-123:{index}" for index in range(1, 7)],
                [hook_payload["source_event_id"] for hook_payload in hook_payloads],
            )
            for hook_payload in hook_payloads:
                self.assertEqual("run-123", hook_payload["run_id"])
                self.assertTrue(hook_payload["emitted_time"].isdigit())
            # Turn-scoped events carry the turn identity, heartbeat count,
            # and activity recency the daemon consumes.
            heartbeat_payload = hook_payloads[2]
            self.assertEqual(1, heartbeat_payload["turn_index"])
            self.assertEqual("1", heartbeat_payload["session_id"])
            self.assertEqual(3, heartbeat_payload["heartbeat_count"])
            self.assertEqual(
                "2026-06-11T12:01:30Z", heartbeat_payload["last_output_at"]
            )
            # Paused carries the attention-mapping reason for the daemon.
            paused_payload = hook_payloads[4]
            self.assertEqual("verify-failed", paused_payload["pause_reason"])
            self.assertEqual("check exploded", paused_payload["pause_message"])
            # The allocated counter is durable in state.json.
            state_payload = json.loads(
                Path(str(payload["state_path"])).read_text(encoding="utf-8")
            )
            self.assertEqual(6, state_payload["agent_mux_sequence"])
            self.assertEqual(6, payload["agent_mux_sequence"])
