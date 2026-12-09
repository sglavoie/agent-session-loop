"""MailboxPollTests.

Split from tests/test_asl_control.py. The live-turn scheduler and wakeup tests
live in tests/test_asl_control_live_turn_scheduler.py and
tests/test_asl_control_live_turn_wakeup.py."""

from __future__ import annotations

import hashlib
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    control_queue,
    events,
    mailbox,
    mailbox_appenders,
    mailbox_constants,
    mailbox_models,
    run_control,
    run_coordination_control,
    run_coordination_mailbox_poll,
    run_persistence,
)
from tests.support import (
    read_jsonl,
)


class MailboxPollTests(unittest.TestCase):
    """Validate live mailbox observation is metadata-only and fail-open."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.plan_dir = self.tmp / "plan"
        self.state_dir = self.tmp / "state"
        self.plan_dir.mkdir()
        (self.plan_dir / "manifest.md").write_text("# m\n", encoding="utf-8")
        (self.plan_dir / "context.md").write_text("# c\n", encoding="utf-8")
        self.event_path = self.tmp / "events.jsonl"
        self.payload: dict[str, object] = {
            "run_id": "run-1",
            "control": run_coordination_control.initial_control_payload(),
        }
        self.control_payload = dict(self.payload["control"])  # type: ignore[arg-type]
        self.persistence = run_persistence._RunPersistence()
        self.poll = run_coordination_mailbox_poll.MailboxPoll(
            plan_dir=self.plan_dir,
            state_dir_arg=str(self.state_dir),
            control_state=run_control.RunControlState(current_harness="codex"),
            seen_control_ids=set(),
            payload=self.payload,
            event_path=self.event_path,
            control_payload=self.control_payload,
            persistence=self.persistence,
            run_control_lock=threading.Lock(),
        )
        self.poll.set_context(
            {
                "session": 7,
                "session_id": "7",
                "turn_index": 1,
                "total_sessions": 13,
            }
        )

    def mailbox_events(self) -> list[dict[str, object]]:
        if not self.event_path.exists():
            return []
        return [
            record
            for record in read_jsonl(self.event_path)
            if record["name"] == events.MAILBOX_EVENT
        ]

    def test_pending_guidance_emits_once_with_metadata_only(self) -> None:
        historical = mailbox_appenders.append_guidance(
            self.plan_dir,
            "already handled",
            state_dir=self.state_dir,
        )
        mailbox_appenders.append_acknowledgement(
            self.plan_dir,
            historical.seq,
            state_dir=self.state_dir,
        )
        sensitive_text = "Use the token s3cr3t-α without logging it."
        pending = mailbox_appenders.append_guidance(
            self.plan_dir,
            sensitive_text,
            state_dir=self.state_dir,
        )

        self.poll()
        self.poll()

        records = self.mailbox_events()
        self.assertEqual(1, len(records))
        event_payload = records[0]["payload"]
        self.assertEqual(
            {
                "action": events.MAILBOX_ACTION_GUIDANCE_OBSERVED,
                "digest": hashlib.sha256(sensitive_text.encode("utf-8")).hexdigest(),
                "length": len(sensitive_text),
                "message_id": pending.id,
                "run_id": "run-1",
                "seq": pending.seq,
                "session": 7,
                "session_id": "7",
                "total_sessions": 13,
                "turn_index": 1,
            },
            event_payload,
        )
        self.assertNotIn("text", event_payload)
        self.assertNotIn(sensitive_text, self.event_path.read_text(encoding="utf-8"))

    def test_empty_poll_does_not_write_runner_state(self) -> None:
        with mock.patch.object(
            self.persistence,
            "write_state",
            wraps=self.persistence.write_state,
        ) as write_state:
            self.poll()
        write_state.assert_not_called()
        self.assertFalse(self.event_path.exists())

    def test_unchanged_mailbox_skips_full_reads_until_append(self) -> None:
        with mock.patch.object(
            mailbox,
            "read_mailbox",
            wraps=mailbox.read_mailbox,
        ) as read:
            self.poll()
            self.poll()
            pending = mailbox_appenders.append_guidance(
                self.plan_dir,
                "new guidance",
                state_dir=self.state_dir,
            )
            self.poll()
            self.poll()

        self.assertEqual(2, read.call_count)
        self.assertEqual(
            [pending.id],
            [record["payload"]["message_id"] for record in self.mailbox_events()],
        )

    def test_unavailable_change_token_forces_full_reads(self) -> None:
        with (
            mock.patch.object(
                mailbox,
                "mailbox_change_token",
                return_value=mailbox_constants.MAILBOX_CHANGE_TOKEN_UNAVAILABLE,
            ),
            mock.patch.object(
                mailbox,
                "read_mailbox",
                wraps=mailbox.read_mailbox,
            ) as read,
        ):
            self.poll()
            self.poll()

        self.assertEqual(2, read.call_count)

    def test_new_runner_does_not_event_acknowledged_historical_guidance(
        self,
    ) -> None:
        guidance = mailbox_appenders.append_guidance(
            self.plan_dir,
            "historical",
            state_dir=self.state_dir,
        )
        mailbox_appenders.append_acknowledgement(
            self.plan_dir,
            guidance.seq,
            state_dir=self.state_dir,
        )

        self.poll()

        self.assertEqual([], self.mailbox_events())

    def test_mailbox_read_errors_fail_open_after_control_drain(self) -> None:
        control_queue.append_command(
            self.plan_dir,
            control_queue.COMMAND_REQUEST_STOP_AFTER_CURRENT,
            state_dir=self.state_dir,
            command_id="stop-1",
        )
        control_state = run_control.RunControlState(current_harness="codex")
        poll = run_coordination_mailbox_poll.MailboxPoll(
            plan_dir=self.plan_dir,
            state_dir_arg=str(self.state_dir),
            control_state=control_state,
            seen_control_ids=set(),
            payload=self.payload,
            event_path=self.event_path,
            control_payload=self.control_payload,
            persistence=run_persistence._RunPersistence(write_state=False),
            run_control_lock=threading.Lock(),
        )

        for error in (
            OSError("unreadable"),
            mailbox_models.MailboxError(
                mailbox_constants.ERROR_MAILBOX_READ, "unreadable"
            ),
        ):
            with (
                self.subTest(error=type(error).__name__),
                mock.patch.object(
                    mailbox,
                    "read_mailbox",
                    side_effect=error,
                ),
            ):
                poll()

        self.assertTrue(control_state.stop_after_current)
        run_control_events = [
            record
            for record in read_jsonl(self.event_path)
            if record["name"] == events.RUN_CONTROL_EVENT
        ]
        self.assertEqual(
            [
                events.RUN_CONTROL_ACTION_COMMAND_OBSERVED,
                events.RUN_CONTROL_ACTION_STOP_AFTER_CURRENT_REQUESTED,
            ],
            [record["payload"]["action"] for record in run_control_events],
        )
        self.assertEqual([], self.mailbox_events())


if __name__ == "__main__":
    unittest.main()
