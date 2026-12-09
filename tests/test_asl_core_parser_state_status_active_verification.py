"""Active-verification reporting in the status payload and text output.

Split from tests/test_asl_core_parser_state_status_staleness.py."""

from __future__ import annotations

import argparse
import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from agent_session_loop import (
    events,
    plans_snapshot,
    state,
    state_locks,
    state_status,
)
from tests.asl_core_support import ParserAndStateTestsBase
from tests.support import (
    write_plan,
)


class ParserAndStateActiveVerificationTests(ParserAndStateTestsBase):
    def test_status_payload_exposes_active_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            plan_state = state.plan_state_dir(plan_dir, state_dir)
            plan_state.mkdir(parents=True)
            state_path = plan_state / events.STATE_FILE_NAME
            active_verification = {
                "run_id": "20260620T100000Z-1",
                "turn_index": 1,
                "session": 1,
                "session_id": "1",
                "total_sessions": 1,
                "check_count": 2,
                "check_names": ["operator-surface-tests", "operator-surface-compile"],
                "check_kinds": ["command", "command"],
                "started_at": "2026-06-20T10:00:00+00:00",
                "current_check_index": 0,
                "current_check_name": "operator-surface-tests",
                "current_check_kind": "command",
                "current_check_started_at": "2026-06-20T10:00:01+00:00",
                "elapsed_seconds": 2.0,
                "check_elapsed_seconds": 1.0,
                "heartbeat_count": 0,
            }
            state_path.write_text(
                json.dumps(
                    {
                        "ok": True,
                        "paused": False,
                        "run_id": "20260620T100000Z-1",
                        "harness": "claude",
                        "reason": "",
                        "run_started_at": "2026-06-20T10:00:00+00:00",
                        "run_finished_at": None,
                        "duration_seconds": None,
                        "active_turn": None,
                        "active_verification": active_verification,
                    }
                ),
                encoding="utf-8",
            )

            # A run with a check in flight holds its lock; without one the
            # status backfill would (correctly) declare the run abandoned.
            state_locks.acquire_lock(plan_dir, state_dir)
            try:
                payload = state_status.status_payload(
                    plans_snapshot.inspect_plan(plan_dir), state_dir
                )
            finally:
                state_locks.release_lock(plan_dir, state_dir)

            self.assertEqual(active_verification, payload["active_verification"])
            self.assertEqual(
                active_verification,
                payload["runner_state"]["active_verification"],
            )

    def test_status_payload_active_verification_null_when_idle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            plan_state = state.plan_state_dir(plan_dir, state_dir)
            plan_state.mkdir(parents=True)
            state_path = plan_state / events.STATE_FILE_NAME
            state_path.write_text(
                json.dumps(
                    {
                        "ok": True,
                        "paused": False,
                        "run_id": "20260620T100000Z-2",
                        "harness": "claude",
                        "reason": "",
                        "run_started_at": "2026-06-20T10:00:00+00:00",
                        "run_finished_at": None,
                        "duration_seconds": None,
                        "active_turn": None,
                        "active_verification": None,
                    }
                ),
                encoding="utf-8",
            )

            payload = state_status.status_payload(
                plans_snapshot.inspect_plan(plan_dir), state_dir
            )

            self.assertIsNone(payload["active_verification"])
            self.assertIsNone(payload["runner_state"]["active_verification"])

    def test_status_from_args_text_output_renders_active_verification(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            plan_state = state.plan_state_dir(plan_dir, state_dir)
            plan_state.mkdir(parents=True)
            state_path = plan_state / events.STATE_FILE_NAME
            state_path.write_text(
                json.dumps(
                    {
                        "ok": True,
                        "paused": False,
                        "run_id": "20260620T100000Z-3",
                        "harness": "claude",
                        "reason": "",
                        "run_started_at": "2026-06-20T10:00:00+00:00",
                        "run_finished_at": None,
                        "duration_seconds": None,
                        "active_turn": None,
                        "active_verification": {
                            "run_id": "20260620T100000Z-3",
                            "turn_index": 1,
                            "session": 1,
                            "session_id": "1",
                            "total_sessions": 1,
                            "check_count": 2,
                            "check_names": [
                                "operator-surface-tests",
                                "operator-surface-compile",
                            ],
                            "check_kinds": ["command", "command"],
                            "started_at": "2026-06-20T10:00:00+00:00",
                            "current_check_index": 0,
                            "current_check_name": "operator-surface-tests",
                            "current_check_kind": "command",
                            "current_check_started_at": ("2026-06-20T10:00:01+00:00"),
                            "elapsed_seconds": 2.0,
                            "check_elapsed_seconds": 1.0,
                            "heartbeat_count": 0,
                        },
                    }
                ),
                encoding="utf-8",
            )

            args = argparse.Namespace(
                plan_dir=str(plan_dir),
                state_dir=str(state_dir),
                json=False,
            )
            buffer = io.StringIO()
            # A run with a check in flight holds its lock; without one the
            # status backfill would (correctly) declare the run abandoned.
            state_locks.acquire_lock(plan_dir, state_dir)
            try:
                with redirect_stdout(buffer):
                    exit_code = state_status.status_from_args(args)
            finally:
                state_locks.release_lock(plan_dir, state_dir)

            self.assertEqual(0, exit_code)
            output = buffer.getvalue()
            self.assertIn(
                "Active verification: session 1 turn 1 check 1/2 "
                "operator-surface-tests",
                output,
            )
            self.assertIn("Check kind: command", output)
