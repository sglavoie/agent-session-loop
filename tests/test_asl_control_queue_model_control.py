"""Control queue model-control commands.

Split from tests/test_asl_control_queue.py."""

from __future__ import annotations

import json

from agent_session_loop import (
    control_queue,
)
from tests.control_queue_support import ControlQueueTestsBase


class ControlQueueModelControlTests(ControlQueueTestsBase):
    def test_model_control_round_trip_preserves_explicit_operations(self) -> None:
        appended = control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_SET_IMPLEMENTATION_MODEL,
            state_dir=self.state_dir,
            harness="claude",
            harness_model="claude-sonnet-4-5",
            clear_effort=True,
            command_id="model-1",
        )
        self.assertEqual(
            {"operation": "set", "value": "claude-sonnet-4-5"},
            appended.model_operation.to_payload(),
        )
        self.assertEqual(
            {"operation": "clear", "value": None},
            appended.effort_operation.to_payload(),
        )

        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)

        self.assertEqual(("model-1",), result.consumed_ids)
        command = result.accepted[0]
        self.assertEqual("claude", command.harness)
        self.assertEqual("set", command.model_operation.operation)
        self.assertEqual("claude-sonnet-4-5", command.model_operation.value)
        self.assertEqual("clear", command.effort_operation.operation)
        self.assertEqual(
            "unchanged",
            control_queue.ControlCommand(
                id="other",
                command=control_queue.COMMAND_REQUEST_STOP_AFTER_CURRENT,
                harness=None,
                created_at="",
                line_number=1,
            ).model_operation.operation,
        )

    def test_model_control_rejects_missing_conflicting_and_invalid_operations(
        self,
    ) -> None:
        queue_path = self.queue_path()
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        records = (
            {
                "id": "missing",
                "command": "set-implementation-model",
            },
            {
                "id": "model-conflict",
                "command": "set-implementation-model",
                "harness_model": "gpt-5",
                "clear_harness_model": True,
            },
            {
                "id": "effort-conflict",
                "command": "set-implementation-model",
                "effort": "high",
                "clear_effort": True,
            },
            {
                "id": "invalid-clear",
                "command": "set-implementation-model",
                "clear_effort": "yes",
            },
            {
                "id": "invalid-target",
                "command": "set-implementation-model",
                "harness": "gemini",
                "clear_effort": True,
            },
        )
        queue_path.write_text(
            "".join(json.dumps(record) + "\n" for record in records),
            encoding="utf-8",
        )

        result = control_queue.drain_queue(self.plan_dir, state_dir=self.state_dir)

        self.assertEqual((), result.accepted)
        self.assertEqual(
            [
                control_queue.REJECT_MISSING_MODEL_CONTROL_OPERATION,
                control_queue.REJECT_CONFLICTING_MODEL_OPERATION,
                control_queue.REJECT_CONFLICTING_EFFORT_OPERATION,
                control_queue.REJECT_INVALID_CLEAR_OPERATION,
                control_queue.REJECT_INVALID_HARNESS,
            ],
            [rejected.reason for rejected in result.rejected],
        )

    def test_append_model_control_validates_operations(self) -> None:
        invalid_kwargs = (
            {},
            {
                "harness_model": "gpt-5",
                "clear_harness_model": True,
            },
            {
                "effort": "high",
                "clear_effort": True,
            },
            {"harness_model": ""},
            {"clear_effort": "yes"},
        )
        for kwargs in invalid_kwargs:
            with (
                self.subTest(kwargs=kwargs),
                self.assertRaises(control_queue.ControlQueueError),
            ):
                control_queue.append_command(
                    self.plan_dir,
                    control_queue.COMMAND_SET_IMPLEMENTATION_MODEL,
                    state_dir=self.state_dir,
                    **kwargs,
                )
