"""Log tailing, live-turn heartbeats and the active verification key.

Split from tests/test_asl_harness_progress_heartbeat.py."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr
from pathlib import Path

from agent_session_loop import (
    clock,
    events,
    plans_files,
    plans_snapshot,
    run_commit,
    run_payloads,
    run_persistence,
    run_reporting,
    run_selection,
    state,
)
from tests.harness_integration_base import FakeHarnessIntegrationBase
from tests.harness_integration_support import (
    RUN_EXIT_TIMEOUT_SECONDS,
)
from tests.support import (
    REPO_ROOT,
    wait_until,
    write_plan,
)

ASL_TEST_LANE = "integration"


class TailAndHeartbeatTests(FakeHarnessIntegrationBase):
    def test_tail_follows_streaming_logs_across_sessions(self) -> None:
        plan_dir, state_dir, config_home, _fake_codex = self.setup_loop(
            statuses=("pending", "pending")
        )
        run_process = subprocess.Popen(
            self.run_command(plan_dir=plan_dir, state_dir=state_dir, json_output=True),
            cwd=REPO_ROOT,
            env=self.loop_env(
                config_home=config_home,
                mode="streaming-success",
                extra={"FAKE_CODEX_STEP_SLEEP": "0.15"},
            ),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(
            lambda: run_process.kill() if run_process.poll() is None else None
        )

        events_path = (
            state.plan_state_dir(plan_dir, state_dir) / events.EVENTS_FILE_NAME
        )

        def has_first_turn_started():
            if not events_path.exists():
                return False
            return "turn_started" in events_path.read_text(encoding="utf-8")

        wait_until(has_first_turn_started)
        tail_process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "agent_session_loop",
                "tail",
                str(plan_dir),
                "--state-dir",
                str(state_dir),
                "--lines",
                "200",
            ],
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(
            lambda: tail_process.kill() if tail_process.poll() is None else None
        )

        run_stdout, run_stderr = run_process.communicate(
            timeout=RUN_EXIT_TIMEOUT_SECONDS
        )
        tail_stdout, tail_stderr = tail_process.communicate(
            timeout=RUN_EXIT_TIMEOUT_SECONDS
        )
        self.assertEqual("", run_stderr)
        run_payload = json.loads(run_stdout)
        self.assertTrue(run_payload["ok"])
        self.assertEqual([1, 2], run_payload["completed_sessions"])

        self.assertEqual(0, tail_process.returncode, tail_stderr)
        self.assertEqual("", tail_stderr)
        timestamp = r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}\] "
        self.assertRegex(
            tail_stdout,
            timestamp + r"session 1/2 started",
        )
        self.assertIn("session 1/2 finished", tail_stdout)
        self.assertIn("session 2/2 started", tail_stdout)
        self.assertIn("run finished: run ", tail_stdout)
        self.assertNotIn("event turn_started", tail_stdout)
        self.assertIn(
            "stdout session=1 turn=1 | session 1 stdout before completion", tail_stdout
        )
        self.assertIn(
            "stderr session=1 turn=1 | session 1 stderr before completion", tail_stdout
        )
        self.assertIn(
            "stdout session=2 turn=2 | session 2 stdout before completion", tail_stdout
        )
        self.assertIn(
            "stderr session=2 turn=2 | session 2 stderr after completion", tail_stdout
        )

    def test_live_turn_heartbeat_updates_state_events_and_progress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            event_path = tmp_dir / events.EVENTS_FILE_NAME
            state_path = tmp_dir / events.STATE_FILE_NAME
            payload = {"state_path": str(state_path), "active_turn": None}
            active_turn = {
                "run_id": "run-1",
                "turn_index": 1,
                "session": 1,
                "total_sessions": 3,
                "harness": "codex",
                "artifact_dir": str(tmp_dir / "turn"),
                "stdout_path": str(tmp_dir / "stdout.log"),
                "stderr_path": str(tmp_dir / "stderr.log"),
                "last_message_path": str(tmp_dir / "last-message.txt"),
                "result_path": str(tmp_dir / "result.json"),
                "started_at": clock.isoformat(clock.utc_now()),
                "finished_at": None,
                "duration_seconds": None,
                "idle_seconds_since_previous_turn": 0.0,
                "last_activity_at": None,
                "last_activity_stream": None,
                "last_activity_preview": "",
                "last_heartbeat_at": None,
                "elapsed_seconds": 0.0,
                "idle_seconds": 0.0,
                "heartbeat_count": 0,
                "stdout_chars": 0,
                "stderr_chars": 0,
                "action_required": None,
            }
            progress = run_reporting._ProgressReporter(enabled=True)
            stderr = io.StringIO()

            live_turn = run_commit._LiveTurn(
                payload=payload,
                event_path=event_path,
                progress=progress,
                active_turn=active_turn,
                heartbeat_interval=0.01,
            )
            with redirect_stderr(stderr):
                live_turn.start()
                wait_until(
                    lambda: (
                        event_path.exists()
                        and events.TURN_HEARTBEAT_EVENT
                        in event_path.read_text(encoding="utf-8")
                    )
                )
                live_turn.stop()
                live_turn.finish(clock.utc_now())

            state_payload = json.loads(state_path.read_text(encoding="utf-8"))
            event_records = [
                json.loads(line)
                for line in event_path.read_text(encoding="utf-8").splitlines()
            ]
            self.assertIsNone(state_payload["active_turn"])
            self.assertTrue(
                any(
                    record["name"] == events.TURN_HEARTBEAT_EVENT
                    for record in event_records
                )
            )
            heartbeat_payloads = [
                record["payload"]
                for record in event_records
                if record["name"] == events.TURN_HEARTBEAT_EVENT
            ]
            self.assertEqual(
                {"codex"}, {payload["harness"] for payload in heartbeat_payloads}
            )
            stderr_text = stderr.getvalue()
            timestamp = r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] "
            self.assertRegex(
                stderr_text,
                timestamp + r"session 1/3 started",
            )
            self.assertRegex(
                stderr_text,
                timestamp + r"session 1/3 heartbeat \(elapsed",
            )

    def test_initial_and_live_turn_state_include_active_verification_key(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            state_dir = tmp_dir / "state"
            write_plan(plan_dir, ("pending",))
            snapshot = plans_snapshot.inspect_plan(plan_dir)
            plan_state_dir = state.plan_state_dir(plan_dir, state_dir)
            run_id = "run-1"
            run_dir = plan_state_dir / "runs" / run_id
            event_path = plan_state_dir / events.EVENTS_FILE_NAME
            state_path = plan_state_dir / events.STATE_FILE_NAME
            lock_info = state.LockInfo(
                path=plan_state_dir / state.LOCK_FILE_NAME,
                pid=123,
                plan_dir=str(plans_files.canonicalize_path(plan_dir)),
                created_at="2026-06-20T10:00:00+00:00",
                stale=False,
                reason="active",
                raw={},
            )
            args = argparse.Namespace(
                dry_run=False,
                review_harness=None,
                harness="codex",
                harness_model=None,
                effort=None,
                unsafe_bypass=True,
                no_mailbox=False,
                note=None,
                allow_not_loop_ready=False,
            )
            mailbox_activation = run_selection._mailbox_activation_payload(
                args, plan_dir
            )
            payload = run_payloads._initial_payload(
                args=args,
                snapshot=snapshot,
                state_dir=plan_state_dir,
                run_dir=run_dir,
                event_path=event_path,
                state_path=state_path,
                lock_info=lock_info,
                cwd=tmp_dir,
                run_id=run_id,
                commit_mode=None,
                mailbox_activation=mailbox_activation,
            )
            persistence = run_persistence._RunPersistence()

            persistence.write_state(payload)
            initial_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertIn("active_verification", initial_state)
            self.assertIsNone(initial_state["active_verification"])
            self.assertFalse(initial_state["mailbox_enabled"])
            self.assertEqual(
                mailbox_activation,
                initial_state["mailbox_activation"],
            )

            active_turn = {
                "run_id": run_id,
                "turn_index": 1,
                "session": 1,
                "session_id": "1",
                "total_sessions": 1,
                "harness": "codex",
                "artifact_dir": str(run_dir / "turn-0001-session-1"),
                "stdout_path": str(run_dir / "turn-0001-session-1" / "stdout.log"),
                "stderr_path": str(run_dir / "turn-0001-session-1" / "stderr.log"),
                "last_message_path": str(
                    run_dir / "turn-0001-session-1" / "last-message.txt"
                ),
                "result_path": str(run_dir / "turn-0001-session-1" / "result.json"),
                "started_at": clock.isoformat(clock.utc_now()),
                "finished_at": None,
                "duration_seconds": None,
                "idle_seconds_since_previous_turn": 0.0,
                "last_activity_at": None,
                "last_activity_stream": None,
                "last_activity_preview": "",
                "last_heartbeat_at": None,
                "elapsed_seconds": 0.0,
                "idle_seconds": 0.0,
                "heartbeat_count": 0,
                "stdout_chars": 0,
                "stderr_chars": 0,
                "action_required": None,
            }
            live_turn = run_commit._LiveTurn(
                payload=payload,
                event_path=event_path,
                progress=run_reporting._ProgressReporter(enabled=False),
                active_turn=active_turn,
                persistence=persistence,
                heartbeat_interval=60,
            )
            try:
                live_turn.start()
                active_state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertIsInstance(active_state["active_turn"], dict)
                self.assertIn("active_verification", active_state)
                self.assertIsNone(active_state["active_verification"])
            finally:
                live_turn.stop()
                live_turn.finish(clock.utc_now())
