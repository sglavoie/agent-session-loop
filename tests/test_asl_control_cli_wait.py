"""ControlCliWaitTests: receipts and timeout reasons."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from agent_session_loop import (
    control_cli,
    control_cli_wait,
    events,
    run_control,
    state,
)
from tests.asl_control_support import LIVE_WAKEUP
from tests.support import (
    read_jsonl,
    write_plan,
)
from tests.support_asl_control_cli_wait import ControlCliWaitCase


class ControlCliWaitTests(ControlCliWaitCase):
    """`asl control --wait`: receipts and timeout reasons."""

    def test_wait_returns_the_receipt_from_a_live_runner(self) -> None:
        self.mark_run_active()

        with self.background_runner():
            exit_code, payload = self.payload_from(
                control_cli.control_stop_after_current_from_args,
                self.args(wait=True, wait_timeout=10.0),
            )

        self.assertEqual(0, exit_code, payload)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["enqueued"])
        self.assertEqual(LIVE_WAKEUP.to_payload(), payload["signal"])
        self.assertTrue(payload["wait"]["observed"])
        self.assertIsNone(payload["wait"]["terminal_action"])
        self.assertEqual(10.0, payload["wait"]["timeout_seconds"])
        self.assertLessEqual(payload["wait"]["elapsed_seconds"], 10.0)
        # The receipt the CLI saw names the command it just enqueued.
        receipts = [
            record["payload"]
            for record in read_jsonl(self.event_path)
            if record["name"] == events.RUN_CONTROL_EVENT
            and record["payload"]["action"]
            == events.RUN_CONTROL_ACTION_COMMAND_OBSERVED
        ]
        self.assertEqual([payload["command_id"]], [r["command_id"] for r in receipts])

    def test_wait_is_satisfied_by_a_command_that_changes_no_state(self) -> None:
        self.mark_run_active()
        already_stopping = run_control.RunControlState(current_harness="codex")
        already_stopping.toggle_stop_after_current()

        with self.background_runner(control_state=already_stopping):
            exit_code, payload = self.payload_from(
                control_cli.control_stop_after_current_from_args,
                self.args(wait=True, wait_timeout=10.0),
            )

        self.assertEqual(0, exit_code, payload)
        self.assertTrue(payload["wait"]["observed"])
        # The command was already satisfied, so delivery is the only evidence
        # the runner records — and it is enough to end the wait.
        self.assertEqual(
            [events.RUN_CONTROL_ACTION_COMMAND_OBSERVED],
            self.run_control_actions(),
        )

    def test_wait_text_output_names_the_observation(self) -> None:
        self.mark_run_active()

        with self.background_runner():
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                exit_code = control_cli.control_stop_after_current_from_args(
                    self.args(json=False, wait=True, wait_timeout=10.0)
                )

        self.assertEqual(0, exit_code)
        output = buffer.getvalue().splitlines()
        self.assertEqual(1, len(output))
        self.assertIn("observed by the runner", output[0])

    def test_wait_timeout_without_a_runner_reports_no_runner(self) -> None:
        exit_code, payload = self.payload_from(
            control_cli.control_stop_after_current_from_args,
            self.args(wait=True, wait_timeout=0.0),
        )

        self.assertEqual(1, exit_code)
        self.assertFalse(payload["ok"])
        self.assertEqual("no-runner", payload["reason"])
        self.assertTrue(payload["details"]["enqueued"])
        self.assertFalse(payload["details"]["wait"]["observed"])
        self.assertEqual(payload["details"]["command_id"], self.queued_command_ids()[0])
        # The command outlives the failed observation.
        self.assertEqual(1, len(self.queued_command_ids()))

    def test_wait_timeout_with_a_wedged_runner_reports_receipt_timeout(self) -> None:
        # The wakeup lands, but nothing drains the queue, so the wait still
        # times out: a delivered byte promises a drain sooner, never one at all.
        self.mark_run_active()

        exit_code, payload = self.payload_from(
            control_cli.control_stop_after_current_from_args,
            self.args(wait=True, wait_timeout=0.0),
        )

        self.assertEqual(1, exit_code)
        self.assertEqual("receipt-timeout", payload["reason"])
        self.assertEqual(LIVE_WAKEUP.to_payload(), payload["details"]["signal"])
        self.assertFalse(payload["details"]["wait"]["observed"])
        self.assertEqual(1, len(self.queued_command_ids()))

    def test_default_enqueue_neither_waits_nor_reports_a_wait(self) -> None:
        for handler, extra in (
            (control_cli.control_stop_after_current_from_args, {}),
            (
                control_cli.control_abort_from_args,
                {"grace_seconds": None, "reason": None},
            ),
            (
                control_cli.control_select_harness_from_args,
                {"harness": "claude"},
            ),
            (
                control_cli.control_set_model_from_args,
                {
                    "harness": None,
                    "harness_model": "gpt-5.4",
                    "clear_harness_model": False,
                    "effort": None,
                    "clear_effort": False,
                },
            ),
        ):
            with self.subTest(handler=handler.__name__):
                exit_code, payload = self.payload_from(handler, self.args(**extra))

                self.assertEqual(0, exit_code, payload)
                self.assertNotIn("wait", payload)

    def test_timeout_without_wait_is_rejected_before_enqueue(self) -> None:
        exit_code, payload = self.payload_from(
            control_cli.control_stop_after_current_from_args,
            self.args(wait_timeout=5.0),
        )

        self.assertEqual(1, exit_code)
        self.assertEqual("invalid-timeout", payload["reason"])
        self.assertEqual([], self.queued_command_ids())

    def test_unbounded_and_negative_timeouts_are_rejected(self) -> None:
        for requested in (-1.0, float("inf"), float("nan"), 1801.0):
            with self.subTest(timeout=requested):
                exit_code, payload = self.payload_from(
                    control_cli.control_stop_after_current_from_args,
                    self.args(wait=True, wait_timeout=requested),
                )

                self.assertEqual(1, exit_code)
                self.assertEqual("invalid-timeout", payload["reason"])
                self.assertEqual([], self.queued_command_ids())


class UndecodableWaitInputTests(unittest.TestCase):
    # Bytes that are not UTF-8 used to escape as UnicodeDecodeError out of a
    # receipt wait instead of reading like a torn line or a torn state.

    def test_a_non_utf8_event_line_is_skipped_and_its_neighbors_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / events.EVENTS_FILE_NAME
            first = json.dumps({"name": events.RUN_CONTROL_EVENT, "payload": {}})
            last = json.dumps({"name": events.RUN_FINISHED_EVENT, "payload": {}})
            path.write_bytes(
                first.encode() + b'\n{"name": "\xff"}\n' + last.encode() + b"\n"
            )

            records = control_cli_wait._read_wait_records(path)

        self.assertEqual(
            [events.RUN_CONTROL_EVENT, events.RUN_FINISHED_EVENT],
            [record["name"] for record in records],
        )

    def test_a_non_utf8_state_reports_no_active_finalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            state_path = (
                state.plan_state_dir(plan_dir, state_dir) / events.STATE_FILE_NAME
            )
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_bytes(b'{"active_finalization": {"phase": "\xff"}}')

            self.assertIsNone(
                control_cli_wait._active_finalization(plan_dir, str(state_dir))
            )


if __name__ == "__main__":
    unittest.main()
