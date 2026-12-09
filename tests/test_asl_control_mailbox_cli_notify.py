"""Mailbox CLI fast-clear, reply and guidance handling.

Split from tests/test_asl_control.py."""

from __future__ import annotations

import io
from unittest import mock

from agent_session_loop import (
    agent_mux_delivery,
    mailbox,
    mailbox_appenders,
    mailbox_cli_guidance,
    mailbox_cli_replies,
    mailbox_leases,
)
from tests.asl_control_mailbox_cli_support import MailboxCliTestsBase


class MailboxCliTestsPart4(MailboxCliTestsBase):
    def test_predates_fast_clear_still_defers_to_post_append_open_question(
        self,
    ) -> None:
        first = mailbox_appenders.append_question(
            self.plan_dir,
            "First?",
            state_dir=self.state_dir,
            run_id="run-live",
        )
        second = mailbox_appenders.append_question(
            self.plan_dir,
            "Second?",
            state_dir=self.state_dir,
            run_id="run-live",
        )
        # The lease predates `second`, so the projection is captured, but the
        # authoritative post-append re-read still sees `first` open.
        mailbox_leases.write_lease(
            self.plan_dir,
            "00000000-0000-0000-0000-000000000099",
            state_dir=self.state_dir,
            run_id="run-live",
            projection_seq=first.seq,
            unanswered_questions=1,
            latest_unanswered_question_id=first.id,
            latest_unanswered_question_created_at=first.created_at,
        )

        with mock.patch.object(agent_mux_delivery, "notify") as notify:
            code, _payload = self.payload_from(
                mailbox_cli_replies.inbox_reply_from_args,
                self.args(text="Second answer.", to=second.id),
            )

        self.assertEqual(0, code)
        notify.assert_not_called()
        self.assertEqual(
            (first,),
            mailbox.unanswered_questions(
                self.plan_dir,
                state_dir=self.state_dir,
            ),
        )

    def test_predates_fast_clear_rejects_lease_naming_a_different_run(
        self,
    ) -> None:
        mailbox_appenders.append_guidance(
            self.plan_dir,
            "Prefer the flat layout.",
            state_dir=self.state_dir,
        )
        question = mailbox_appenders.append_question(
            self.plan_dir,
            "Which shape?",
            state_dir=self.state_dir,
            run_id="run-live",
        )
        # Same predates shape as the firing case, but the lease attributes a
        # different run; without the run comparison the post-append re-read
        # would find no open questions for `run-other` and fire.
        mailbox_leases.write_lease(
            self.plan_dir,
            "00000000-0000-0000-0000-000000000099",
            state_dir=self.state_dir,
            run_id="run-other",
            projection_seq=1,
            unanswered_questions=0,
        )

        with mock.patch.object(agent_mux_delivery, "notify") as notify:
            code, _payload = self.payload_from(
                mailbox_cli_replies.inbox_reply_from_args,
                self.args(text="Use one object.", to=question.id),
            )

        self.assertEqual(0, code)
        notify.assert_not_called()

    def test_reply_succeeds_when_agent_mux_delivery_fails(self) -> None:
        question = mailbox_appenders.append_question(
            self.plan_dir,
            "Proceed?",
            state_dir=self.state_dir,
            run_id="run-1",
        )
        mailbox_leases.write_lease(
            self.plan_dir,
            "00000000-0000-0000-0000-000000000099",
            state_dir=self.state_dir,
            run_id="run-1",
            projection_seq=question.seq,
            unanswered_questions=1,
            latest_unanswered_question_id=question.id,
            latest_unanswered_question_created_at=question.created_at,
        )

        with mock.patch.object(
            agent_mux_delivery,
            "notify",
            side_effect=RuntimeError("AgentMux unavailable"),
        ):
            code, payload = self.payload_from(
                mailbox_cli_replies.inbox_reply_from_args,
                self.args(text="Proceed.", to=question.id),
            )

        self.assertEqual(0, code)
        self.assertTrue(payload["ok"])
        self.assertEqual("reply", payload["message"]["kind"])

    def test_guidance_reads_multiline_stdin_verbatim(self) -> None:
        body = "first line\nsecond line\n"
        with mock.patch("sys.stdin", io.StringIO(body)):
            code, payload = self.payload_from(
                mailbox_cli_guidance.inbox_guidance_from_args,
                self.args(text_stdin=True),
            )
        self.assertEqual(0, code)
        self.assertEqual(body, payload["message"]["text"])
