"""Mailbox CLI guidance wait text, timeouts and lease heartbeats."""

from __future__ import annotations

import io
import os
import unittest
import uuid
from contextlib import redirect_stdout
from unittest import mock

from agent_session_loop import (
    agent_mux_delivery,
    mailbox,
    mailbox_appenders,
    mailbox_cli_constants,
    mailbox_cli_guidance,
    mailbox_cli_receipts,
    mailbox_cli_replies,
    mailbox_vocabulary,
)
from tests.asl_control_mailbox_cli_support import MailboxCliTestsBase
from tests.support import (
    _write_lock_file,
    _write_state_payload,
)


class MailboxCliGuidanceWaitTests(MailboxCliTestsBase):
    def test_guidance_wait_text_says_delivered_live_and_to_whom(self) -> None:
        self.write_active_turn(run_id="run-live", session_id="5", turn_index=2)
        stdout = io.StringIO()
        with (
            self._deliver_on_first_poll(
                run_id="run-live", session_id="5", turn_index=2, harness="codex"
            ),
            redirect_stdout(stdout),
        ):
            code = mailbox_cli_guidance.inbox_guidance_from_args(
                self.args(
                    text="Deliver me.",
                    json=False,
                    wait_delivered=True,
                    wait_timeout=5.0,
                )
            )

        self.assertEqual(0, code)
        output = stdout.getvalue()
        self.assertIn("Guidance delivered live to codex", output)
        self.assertNotIn("Guidance sent", output)

    def test_guidance_wait_text_says_queued_and_why(self) -> None:
        self.write_active_turn(run_id="run-live", session_id="5", turn_index=2)
        stdout = io.StringIO()
        with (
            self._deliver_on_first_poll(
                delivery_state=mailbox_vocabulary.GUIDANCE_STATE_DEFERRED,
                delivery_reason=mailbox_vocabulary.GUIDANCE_REASON_UNSUPPORTED_ACTIVE_STEER,
                run_id="run-live",
                session_id="5",
                turn_index=2,
                harness="copilot",
            ),
            redirect_stdout(stdout),
        ):
            code = mailbox_cli_guidance.inbox_guidance_from_args(
                self.args(
                    text="Maybe later.",
                    json=False,
                    wait_delivered=True,
                    wait_timeout=5.0,
                )
            )

        self.assertEqual(0, code)
        output = stdout.getvalue()
        self.assertIn("Guidance queued but not delivered", output)
        self.assertIn("this harness cannot be steered mid-turn", output)
        self.assertNotIn("Guidance sent", output)

    def test_guidance_wait_timeout_keeps_the_append_successful(self) -> None:
        code, payload = self.payload_from(
            mailbox_cli_guidance.inbox_guidance_from_args,
            self.args(text="Nobody home.", wait_delivered=True, wait_timeout=0.0),
        )

        self.assertEqual(0, code)
        self.assertTrue(payload["appended"])
        self.assertTrue(payload["waited"])
        self.assertFalse(payload["delivered"])
        self.assertEqual(
            mailbox_vocabulary.GUIDANCE_STATE_QUEUED, payload["delivery_state"]
        )
        self.assertIsNone(payload["delivery_reason"])
        # The guidance is durable regardless of what the wait observed.
        view = mailbox.read_mailbox(self.plan_dir, state_dir=self.state_dir)
        self.assertEqual(
            [payload["message"]["id"]],
            [message.id for message in view.deliverable_guidance],
        )

    def test_guidance_wait_timeout_defaults_to_thirty_seconds(self) -> None:
        observed: dict[str, float] = {}

        def capture(plan_dir, guidance_id, *, state_dir, timeout, active_turn):
            observed["timeout"] = timeout
            return None

        with mock.patch.object(
            mailbox_cli_receipts, "wait_for_guidance_delivery", side_effect=capture
        ):
            code, _payload = self.payload_from(
                mailbox_cli_guidance.inbox_guidance_from_args,
                self.args(text="Default me.", wait_delivered=True),
            )

        self.assertEqual(0, code)
        self.assertEqual(
            mailbox_cli_constants.DEFAULT_GUIDANCE_DELIVERED_TIMEOUT_SECONDS,
            observed["timeout"],
        )

    def test_guidance_timeout_without_wait_is_refused_before_appending(self) -> None:
        code, payload = self.payload_from(
            mailbox_cli_guidance.inbox_guidance_from_args,
            self.args(text="Too eager.", wait_timeout=5.0),
        )

        self.assertEqual(1, code)
        self.assertEqual("invalid-timeout", payload["reason"])
        self.assertEqual(
            (),
            mailbox.read_mailbox(self.plan_dir, state_dir=self.state_dir).messages,
        )

    def test_guidance_wait_rejects_unbounded_timeouts(self) -> None:
        for requested in (-1.0, float("inf"), float("nan"), 1801.0):
            with self.subTest(timeout=requested):
                code, payload = self.payload_from(
                    mailbox_cli_guidance.inbox_guidance_from_args,
                    self.args(
                        text="Forever?", wait_delivered=True, wait_timeout=requested
                    ),
                )

                self.assertEqual(1, code)
                self.assertEqual("invalid-timeout", payload["reason"])

    def test_inbox_guidance_heartbeats_fresh_projected_lease(self) -> None:
        question = mailbox_appenders.append_question(
            self.plan_dir,
            "Which shape?",
            state_dir=self.state_dir,
            run_id="run-live",
        )
        supervisor_id = str(uuid.uuid4())
        original = self._write_projected_lease(supervisor_id, question)

        code, payload = self.payload_from(
            mailbox_cli_guidance.inbox_guidance_from_args,
            self.args(text="Keep the parser lazy."),
        )

        self.assertEqual(0, code)
        after = self._lease_on_disk()
        self.assert_heartbeat(original, after)
        self.assertEqual(supervisor_id, after.supervisor_id)
        self.assertEqual(supervisor_id, payload["supervisor_id"])

    def test_inbox_reply_heartbeats_fresh_projected_lease(self) -> None:
        question = mailbox_appenders.append_question(
            self.plan_dir,
            "Which shape?",
            state_dir=self.state_dir,
            run_id="run-live",
        )
        supervisor_id = str(uuid.uuid4())
        original = self._write_projected_lease(supervisor_id, question)

        with mock.patch.object(
            agent_mux_delivery,
            "notify",
            return_value={"final_status": "accepted"},
        ):
            code, payload = self.payload_from(
                mailbox_cli_replies.inbox_reply_from_args,
                self.args(text="Use one object.", to=question.id),
            )

        self.assertEqual(0, code)
        after = self._lease_on_disk()
        self.assert_heartbeat(original, after)
        self.assertEqual(supervisor_id, after.supervisor_id)
        self.assertEqual(supervisor_id, payload["supervisor_id"])

    def test_inbox_resolve_heartbeats_and_appends_owned_resolution(self) -> None:
        _write_state_payload(
            self.plan_dir,
            self.state_dir,
            {"run_id": "run-live", "ok": True, "paused": False},
        )
        _write_lock_file(self.plan_dir, self.state_dir, pid=os.getpid())
        question = mailbox_appenders.append_question(
            self.plan_dir,
            "Proceed without an answer?",
            state_dir=self.state_dir,
            run_id="run-live",
        )
        supervisor_id = str(uuid.uuid4())
        original = self._write_projected_lease(supervisor_id, question)

        code, payload = self.payload_from(
            mailbox_cli_replies.inbox_resolve_from_args,
            self.args(
                action="continue",
                note="Informational only.",
                to=question.id,
            ),
        )

        self.assertEqual(0, code)
        self.assertEqual("inbox-resolve", payload["command"])
        self.assertEqual("run-live", payload["run_id"])
        self.assertEqual("resolution", payload["message"]["kind"])
        self.assertEqual("continue", payload["message"]["action"])
        self.assertEqual("Informational only.", payload["message"]["note"])
        self.assertEqual(question.id, payload["message"]["to"])
        after = self._lease_on_disk()
        self.assert_heartbeat(original, after)
        self.assertEqual(supervisor_id, after.supervisor_id)
        resolution = mailbox.find_resolution(
            self.plan_dir,
            question.id,
            state_dir=self.state_dir,
        )
        self.assertIsNotNone(resolution)
        assert resolution is not None
        self.assertEqual(payload["message"]["id"], resolution.id)


if __name__ == "__main__":
    unittest.main()
