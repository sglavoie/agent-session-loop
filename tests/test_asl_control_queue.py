"""Control queue append/drain round trips and abort commands.

Split from tests/test_asl_control.py."""

from __future__ import annotations

import json

from agent_session_loop import (
    control_queue,
)
from tests.control_queue_support import ControlQueueTestsBase
from tests.support import (
    read_jsonl,
)


class ControlQueueTests(ControlQueueTestsBase):
    def test_append_then_drain_round_trip(self) -> None:
        cmd = control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_REQUEST_STOP_AFTER_CURRENT,
            state_dir=self.state_dir,
            command_id="cmd-1",
            created_at="2026-06-24T00:00:00+00:00",
        )
        self.assertEqual("cmd-1", cmd.id)
        self.assertEqual(
            control_queue.COMMAND_REQUEST_STOP_AFTER_CURRENT,
            cmd.command,
        )
        self.assertIsNone(cmd.harness)

        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)
        self.assertEqual(("cmd-1",), result.consumed_ids)
        self.assertEqual(1, len(result.accepted))
        self.assertEqual(
            control_queue.COMMAND_REQUEST_STOP_AFTER_CURRENT,
            result.accepted[0].command,
        )
        self.assertEqual((), result.rejected)
        # Queue file is left truncated, not deleted.
        self.assertTrue(self.queue_path().exists())
        self.assertEqual("", self.queue_path().read_text(encoding="utf-8"))

    def test_drain_missing_file_is_empty_result(self) -> None:
        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)
        self.assertEqual((), result.accepted)
        self.assertEqual((), result.rejected)
        self.assertEqual(self.queue_path(), result.queue_path)

    def test_drain_preserves_order_across_commands(self) -> None:
        control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_REQUEST_STOP_AFTER_CURRENT,
            state_dir=self.state_dir,
            command_id="a",
        )
        control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_SELECT_FUTURE_HARNESS,
            state_dir=self.state_dir,
            harness="claude",
            command_id="b",
        )
        control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_SET_IMPLEMENTATION_MODEL,
            state_dir=self.state_dir,
            harness_model="claude-sonnet-4-5",
            command_id="model",
        )
        control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_SELECT_FUTURE_HARNESS,
            state_dir=self.state_dir,
            harness="codex",
            command_id="c",
        )
        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)
        self.assertEqual(
            ["a", "b", "model", "c"],
            [cmd.id for cmd in result.accepted],
        )
        self.assertEqual(
            [None, "claude", None, "codex"],
            [cmd.harness for cmd in result.accepted],
        )
        self.assertEqual(
            "set",
            result.accepted[2].model_operation.operation,
        )

    def test_abort_round_trip_preserves_grace_and_reason(self) -> None:
        appended = control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_REQUEST_ABORT_TURN,
            state_dir=self.state_dir,
            grace_seconds=30,
            reason="supervisor asked for a hard stop",
            command_id="abort-1",
        )
        self.assertEqual(30, appended.grace_seconds)
        self.assertEqual("supervisor asked for a hard stop", appended.reason)
        self.assertIsNone(appended.harness)

        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)

        self.assertEqual((), result.rejected)
        self.assertEqual(("abort-1",), result.consumed_ids)
        command = result.accepted[0]
        self.assertEqual(control_queue.COMMAND_REQUEST_ABORT_TURN, command.command)
        self.assertEqual(30, command.grace_seconds)
        self.assertEqual("supervisor asked for a hard stop", command.reason)
        self.assertEqual(30, command.to_payload()["grace_seconds"])

    def test_abort_without_optional_fields_gets_the_default_grace(self) -> None:
        appended = control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_REQUEST_ABORT_TURN,
            state_dir=self.state_dir,
            command_id="abort-default",
        )
        self.assertEqual(
            control_queue.DEFAULT_ABORT_GRACE_SECONDS, appended.grace_seconds
        )
        self.assertIsNone(appended.reason)

        # The written line is self-describing: the consumer never has to know
        # the producer's default.
        lines = read_jsonl(self.queue_path())
        self.assertEqual(
            control_queue.DEFAULT_ABORT_GRACE_SECONDS,
            lines[0]["grace_seconds"],
        )
        self.assertNotIn("reason", lines[0])

        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)
        self.assertEqual(
            control_queue.DEFAULT_ABORT_GRACE_SECONDS,
            result.accepted[0].grace_seconds,
        )
        self.assertIsNone(result.accepted[0].reason)

    def test_drain_preserves_order_with_abort_interleaved(self) -> None:
        control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_SELECT_FUTURE_HARNESS,
            state_dir=self.state_dir,
            harness="claude",
            command_id="harness",
        )
        control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_REQUEST_ABORT_TURN,
            state_dir=self.state_dir,
            grace_seconds=5,
            command_id="abort",
        )
        control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_REQUEST_STOP_AFTER_CURRENT,
            state_dir=self.state_dir,
            command_id="stop",
        )

        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)

        self.assertEqual(
            ["harness", "abort", "stop"],
            [cmd.id for cmd in result.accepted],
        )
        self.assertEqual(
            [None, 5, None],
            [cmd.grace_seconds for cmd in result.accepted],
        )

    def test_append_rejects_malformed_abort_grace_and_reason(self) -> None:
        cases = (
            ({"grace_seconds": 0}, control_queue.REJECT_INVALID_GRACE),
            ({"grace_seconds": -1}, control_queue.REJECT_INVALID_GRACE),
            (
                {"grace_seconds": (control_queue.MAX_ABORT_GRACE_SECONDS + 1)},
                control_queue.REJECT_INVALID_GRACE,
            ),
            # bool is an int subclass; `True` must not read as 1 second.
            ({"grace_seconds": True}, control_queue.REJECT_INVALID_GRACE),
            ({"reason": ""}, control_queue.REJECT_INVALID_REASON),
        )
        for kwargs, expected in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(control_queue.ControlQueueError) as raised:
                    control_queue.append_command(
                        self.plan_dir,
                        control_queue.COMMAND_REQUEST_ABORT_TURN,
                        state_dir=self.state_dir,
                        **kwargs,
                    )
                self.assertEqual(expected, str(raised.exception))

        # Nothing malformed reached the queue file.
        self.assertFalse(self.queue_path().exists())

    def test_drain_rejects_malformed_abort_grace_and_reason(self) -> None:
        queue_path = self.queue_path()
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        records = (
            {"id": "zero", "command": "request-abort-turn", "grace_seconds": 0},
            {
                "id": "negative",
                "command": "request-abort-turn",
                "grace_seconds": -30,
            },
            {
                "id": "absurd",
                "command": "request-abort-turn",
                "grace_seconds": control_queue.MAX_ABORT_GRACE_SECONDS + 1,
            },
            {
                "id": "not-a-number",
                "command": "request-abort-turn",
                "grace_seconds": "120",
            },
            {
                "id": "boolean",
                "command": "request-abort-turn",
                "grace_seconds": True,
            },
            {
                "id": "empty-reason",
                "command": "request-abort-turn",
                "reason": "",
            },
            {
                "id": "ok",
                "command": "request-abort-turn",
                "grace_seconds": 45,
                "reason": "wind down",
            },
        )
        queue_path.write_text(
            "".join(json.dumps(record) + "\n" for record in records),
            encoding="utf-8",
        )

        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)

        self.assertEqual(("ok",), result.consumed_ids)
        self.assertEqual(
            [
                control_queue.REJECT_INVALID_GRACE,
                control_queue.REJECT_INVALID_GRACE,
                control_queue.REJECT_INVALID_GRACE,
                control_queue.REJECT_INVALID_GRACE,
                control_queue.REJECT_INVALID_GRACE,
                control_queue.REJECT_INVALID_REASON,
            ],
            [command.reason for command in result.rejected],
        )
        self.assertEqual(45, result.accepted[0].grace_seconds)
        self.assertEqual("wind down", result.accepted[0].reason)
