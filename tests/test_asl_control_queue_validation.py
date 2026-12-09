"""Control queue rejection of duplicate, malformed and unknown commands.

Split from tests/test_asl_control_queue.py."""

from __future__ import annotations

from agent_session_loop import (
    control_queue,
)
from tests.control_queue_support import ControlQueueTestsBase


class ControlQueueValidationTests(ControlQueueTestsBase):
    def test_duplicate_id_rejected_via_seen_ids(self) -> None:
        control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_REQUEST_STOP_AFTER_CURRENT,
            state_dir=self.state_dir,
            command_id="dup",
        )
        result = control_queue.drain_queue(
            self.plan_dir, state_dir=self.state_dir, seen_ids={"dup"}
        )
        self.assertEqual((), result.accepted)
        self.assertEqual(1, len(result.rejected))
        self.assertEqual(control_queue.REJECT_DUPLICATE_ID, result.rejected[0].reason)
        self.assertEqual("dup", result.rejected[0].detail)

    def test_invalid_json_line_rejected_other_lines_processed(self) -> None:
        queue_path = self.queue_path()
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        queue_path.write_text(
            'not-json\n{"id":"ok","command":"request-stop-after-current"}\n',
            encoding="utf-8",
        )
        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)
        self.assertEqual(("ok",), result.consumed_ids)
        self.assertEqual(1, len(result.rejected))
        self.assertEqual(control_queue.REJECT_INVALID_JSON, result.rejected[0].reason)
        self.assertEqual(1, result.rejected[0].line_number)

    def test_unknown_command_rejected(self) -> None:
        queue_path = self.queue_path()
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        queue_path.write_text(
            '{"id":"x","command":"reboot-the-runner"}\n',
            encoding="utf-8",
        )
        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)
        self.assertEqual((), result.accepted)
        self.assertEqual(1, len(result.rejected))
        self.assertEqual(
            control_queue.REJECT_UNKNOWN_COMMAND, result.rejected[0].reason
        )

    def test_select_future_harness_requires_known_harness(self) -> None:
        queue_path = self.queue_path()
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        queue_path.write_text(
            '{"id":"a","command":"select-future-harness","harness":"gpt5"}\n'
            '{"id":"b","command":"select-future-harness"}\n',
            encoding="utf-8",
        )
        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)
        self.assertEqual((), result.accepted)
        self.assertEqual(
            [
                control_queue.REJECT_INVALID_HARNESS,
                control_queue.REJECT_MISSING_HARNESS,
            ],
            [reject.reason for reject in result.rejected],
        )

    def test_missing_id_rejected(self) -> None:
        queue_path = self.queue_path()
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        queue_path.write_text(
            '{"command":"request-stop-after-current"}\n'
            '{"id":"","command":"request-stop-after-current"}\n',
            encoding="utf-8",
        )
        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)
        self.assertEqual((), result.accepted)
        self.assertEqual(
            [control_queue.REJECT_MISSING_ID, control_queue.REJECT_MISSING_ID],
            [reject.reason for reject in result.rejected],
        )

    def test_append_rejects_invalid_harness(self) -> None:
        with self.assertRaises(control_queue.ControlQueueError):
            control_queue.append_command(
                self.plan_dir,
                control_queue.COMMAND_SELECT_FUTURE_HARNESS,
                state_dir=self.state_dir,
                harness="gpt5",
            )

    def test_append_rejects_unknown_command(self) -> None:
        with self.assertRaises(control_queue.ControlQueueError):
            control_queue.append_command(
                self.plan_dir,
                "reboot",  # type: ignore[arg-type]
                state_dir=self.state_dir,
            )
