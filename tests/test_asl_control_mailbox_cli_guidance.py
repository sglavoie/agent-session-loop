"""Mailbox CLI guidance and reply waits and lease heartbeats.

Split from tests/test_asl_control.py."""

from __future__ import annotations

import io
import uuid
from contextlib import redirect_stdout
from unittest import mock

from agent_session_loop import (
    mailbox,
    mailbox_appenders,
    mailbox_cli_constants,
    mailbox_cli_guidance,
    mailbox_cli_receipts,
    mailbox_cli_replies,
    mailbox_constants,
    mailbox_leases,
    mailbox_models,
    mailbox_vocabulary,
    mailbox_waits,
)
from tests.asl_control_mailbox_cli_support import MailboxCliTestsBase


class MailboxCliTests(MailboxCliTestsBase):
    def test_reply_consumption_timeout_keeps_successful_append_truthful(self) -> None:
        self.write_active_turn(run_id="run-live", session_id="5", turn_index=2)
        question, _wait_start = mailbox_waits.append_wait_question(
            self.plan_dir,
            "Need answer",
            state_dir=self.state_dir,
            run_id="run-live",
            session_id="5",
            turn_index=2,
            waiter_origin=mailbox_vocabulary.WAITER_ORIGIN_WORKER,
        )
        with mock.patch.object(
            mailbox_cli_receipts, "wait_for_receipt", return_value=None
        ):
            code, payload = self.payload_from(
                mailbox_cli_replies.inbox_reply_from_args,
                self.args(
                    to=question.id,
                    text="answer",
                    wait_consumed=True,
                    wait_timeout=0,
                ),
            )
        self.assertEqual(0, code)
        self.assertTrue(payload["ok"])
        self.assertEqual("accepted", payload["delivery_state"])
        self.assertFalse(payload["consumed"])
        self.assertIsNone(payload["receipt"])
        self.assertTrue(payload["waited"])
        self.assertTrue(payload["timed_out"])

    def test_reply_json_exposes_consumption_receipt(self) -> None:
        self.write_active_turn(run_id="run-live", session_id="5", turn_index=2)
        question, wait_start = mailbox_waits.append_wait_question(
            self.plan_dir,
            "Need answer",
            state_dir=self.state_dir,
            run_id="run-live",
            session_id="5",
            turn_index=2,
            waiter_origin=mailbox_vocabulary.WAITER_ORIGIN_WORKER,
        )
        receipt = mailbox_models.MailboxMessage(
            seq=4,
            id=str(uuid.uuid4()),
            kind=mailbox_vocabulary.KIND_RECEIPT,
            created_at="2026-08-01T00:00:00+00:00",
            to=question.id,
            wait_id=wait_start.id,
            closure_id=str(uuid.uuid4()),
        )
        with mock.patch.object(
            mailbox_cli_receipts, "wait_for_receipt", return_value=receipt
        ):
            code, payload = self.payload_from(
                mailbox_cli_replies.inbox_reply_from_args,
                self.args(
                    to=question.id,
                    text="answer",
                    wait_consumed=True,
                    wait_timeout=1,
                ),
            )
        self.assertEqual(0, code)
        self.assertEqual("consumed", payload["delivery_state"])
        self.assertTrue(payload["consumed"])
        self.assertEqual(receipt.id, payload["receipt"]["id"])
        self.assertTrue(payload["waited"])
        self.assertFalse(payload["timed_out"])

    def test_reply_skips_a_consumption_wait_no_run_can_end(self) -> None:
        # A reply is still accepted, for a later turn to collect, but only the
        # owning run writes a receipt, so waiting for one without it can only
        # time out.
        for active_run, reason in (
            (None, mailbox_cli_constants.ERROR_NO_ACTIVE_RUN),
            ("run-live", mailbox_constants.REJECT_QUESTION_NOT_OPEN),
        ):
            with self.subTest(active_run=active_run):
                if active_run is not None:
                    self.write_active_turn(run_id=active_run)
                question = mailbox_appenders.append_question(
                    self.plan_dir,
                    "Asked by an earlier run",
                    state_dir=self.state_dir,
                    run_id="run-earlier",
                )
                with mock.patch.object(
                    mailbox_cli_receipts, "wait_for_receipt"
                ) as wait:
                    code, payload = self.payload_from(
                        mailbox_cli_replies.inbox_reply_from_args,
                        self.args(
                            to=question.id,
                            text="answer",
                            wait_consumed=True,
                            wait_timeout=300,
                        ),
                    )
                self.assertEqual(0, code)
                self.assertTrue(payload["ok"])
                wait.assert_not_called()
                self.assertFalse(payload["waited"])
                self.assertFalse(payload["timed_out"])
                self.assertFalse(payload["consumed"])
                self.assertEqual(reason, payload["unconsumable_reason"])

    def test_closures_report_whether_they_waited_for_consumption(self) -> None:
        self.write_active_turn(run_id="run-live", session_id="5", turn_index=2)
        for handler, extra in (
            (mailbox_cli_replies.inbox_reply_from_args, {"text": "answer"}),
            (
                mailbox_cli_replies.inbox_resolve_from_args,
                {"action": mailbox_vocabulary.RESOLUTION_ACTION_CONTINUE},
            ),
        ):
            for wait_consumed in (False, True):
                with self.subTest(handler=handler.__name__, wait=wait_consumed):
                    question = mailbox_appenders.append_question(
                        self.plan_dir,
                        "Need answer",
                        state_dir=self.state_dir,
                        run_id="run-live",
                    )
                    with mock.patch.object(
                        mailbox_cli_receipts, "wait_for_receipt", return_value=None
                    ):
                        code, payload = self.payload_from(
                            handler,
                            self.args(
                                to=question.id,
                                wait_consumed=wait_consumed,
                                wait_timeout=0 if wait_consumed else None,
                                **extra,
                            ),
                        )
                    self.assertEqual(0, code)
                    self.assertFalse(payload["consumed"])
                    self.assertEqual(wait_consumed, payload["waited"])
                    self.assertEqual(wait_consumed, payload["timed_out"])

    def test_guidance_and_reply_append_records_and_renew_lease(self) -> None:
        code, guidance_payload = self.payload_from(
            mailbox_cli_guidance.inbox_guidance_from_args,
            self.args(text="Keep the parser lazy."),
        )
        self.assertEqual(0, code)
        self.assertEqual("inbox-guidance", guidance_payload["command"])
        self.assertEqual("guidance", guidance_payload["message"]["kind"])
        self.assertEqual("Keep the parser lazy.", guidance_payload["message"]["text"])
        first_lease = mailbox_leases.read_lease(
            self.plan_dir,
            state_dir=self.state_dir,
        )
        self.assertTrue(first_lease.fresh)
        self.assertEqual(guidance_payload["supervisor_id"], first_lease.supervisor_id)

        question = mailbox_appenders.append_question(
            self.plan_dir,
            "Which shape?",
            state_dir=self.state_dir,
        )
        code, reply_payload = self.payload_from(
            mailbox_cli_replies.inbox_reply_from_args,
            self.args(text="Use one object.", to=question.id),
        )
        self.assertEqual(0, code)
        self.assertEqual("reply", reply_payload["message"]["kind"])
        self.assertEqual(question.id, reply_payload["message"]["to"])
        self.assertEqual(
            "Use one object.",
            mailbox.find_reply(
                self.plan_dir,
                question.id,
                state_dir=self.state_dir,
            ).text,
        )
        second_lease = mailbox_leases.read_lease(
            self.plan_dir,
            state_dir=self.state_dir,
        )
        self.assertEqual(reply_payload["supervisor_id"], second_lease.supervisor_id)

    def test_guidance_without_wait_reports_what_it_did_not_observe(self) -> None:
        """The old line said "Queued guidance"; it now says why that is all.

        Without ``--wait-delivered`` nothing looked for a delivery, so the only
        truthful report is that the record is durable and undelivered so far --
        never that it was sent.
        """
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = mailbox_cli_guidance.inbox_guidance_from_args(
                self.args(text="Keep going.", json=False)
            )

        self.assertEqual(0, code)
        output = stdout.getvalue()
        self.assertIn("Guidance queued but not delivered", output)
        self.assertIn("no delivery wait requested", output)
        self.assertNotIn("sent", output)

        code, payload = self.payload_from(
            mailbox_cli_guidance.inbox_guidance_from_args,
            self.args(text="Keep going again."),
        )
        self.assertEqual(0, code)
        self.assertTrue(payload["appended"])
        self.assertFalse(payload["waited"])
        self.assertFalse(payload["delivered"])
        self.assertEqual(
            mailbox_vocabulary.GUIDANCE_STATE_QUEUED, payload["delivery_state"]
        )
        self.assertIsNone(payload["delivery"])

    def test_guidance_wait_reports_the_delivery_that_ended_it(self) -> None:
        self.write_active_turn(run_id="run-live", session_id="5", turn_index=2)
        with self._deliver_on_first_poll(
            run_id="run-live", session_id="5", turn_index=2, harness="codex"
        ):
            code, payload = self.payload_from(
                mailbox_cli_guidance.inbox_guidance_from_args,
                self.args(text="Deliver me.", wait_delivered=True, wait_timeout=5.0),
            )

        self.assertEqual(0, code)
        self.assertTrue(payload["appended"])
        self.assertTrue(payload["waited"])
        self.assertTrue(payload["delivered"])
        self.assertEqual(
            mailbox_vocabulary.GUIDANCE_STATE_DELIVERED_LIVE, payload["delivery_state"]
        )
        self.assertEqual(
            mailbox_vocabulary.GUIDANCE_REASON_DELIVERED, payload["delivery_reason"]
        )
        self.assertEqual(
            payload["message"]["id"],
            payload["delivery"]["to"],
        )

    def test_guidance_wait_reports_a_deferral_for_the_active_turn(self) -> None:
        self.write_active_turn(run_id="run-live", session_id="5", turn_index=2)
        with self._deliver_on_first_poll(
            delivery_state=mailbox_vocabulary.GUIDANCE_STATE_DEFERRED,
            delivery_reason=mailbox_vocabulary.GUIDANCE_REASON_HARNESS_UNSUPPORTED,
            run_id="run-live",
            session_id="5",
            turn_index=2,
        ):
            code, payload = self.payload_from(
                mailbox_cli_guidance.inbox_guidance_from_args,
                self.args(text="Maybe later.", wait_delivered=True, wait_timeout=5.0),
            )

        # A deferral is a real answer for this turn, but it is not a delivery,
        # and the durable append still succeeded.
        self.assertEqual(0, code)
        self.assertTrue(payload["appended"])
        self.assertFalse(payload["delivered"])
        self.assertEqual(
            mailbox_vocabulary.GUIDANCE_STATE_DEFERRED, payload["delivery_state"]
        )
        self.assertEqual(
            mailbox_vocabulary.GUIDANCE_REASON_HARNESS_UNSUPPORTED,
            payload["delivery_reason"],
        )

    def test_guidance_wait_ignores_a_deferral_from_another_turn(self) -> None:
        self.write_active_turn(run_id="run-live", session_id="5", turn_index=2)
        with self._deliver_on_first_poll(
            delivery_state=mailbox_vocabulary.GUIDANCE_STATE_DEFERRED,
            delivery_reason=mailbox_vocabulary.GUIDANCE_REASON_STALE_TURN,
            run_id="run-live",
            session_id="5",
            turn_index=1,
        ):
            code, payload = self.payload_from(
                mailbox_cli_guidance.inbox_guidance_from_args,
                self.args(text="Stale news.", wait_delivered=True, wait_timeout=0.0),
            )

        self.assertEqual(0, code)
        self.assertFalse(payload["delivered"])
        self.assertEqual(
            mailbox_vocabulary.GUIDANCE_STATE_QUEUED, payload["delivery_state"]
        )
        self.assertIsNone(payload["delivery"])

    def test_guidance_wait_ignores_an_unconfirmed_attempt(self) -> None:
        """``awaiting-confirmation`` is not an answer, so it never ends a wait.

        The attempt is still running: reporting it would tell a supervisor the
        guidance was not delivered about guidance that is very likely about to
        be.
        """
        self.write_active_turn(run_id="run-live", session_id="5", turn_index=2)
        with self._deliver_on_first_poll(
            delivery_state=mailbox_vocabulary.GUIDANCE_STATE_DEFERRED,
            delivery_reason=mailbox_vocabulary.GUIDANCE_REASON_AWAITING_CONFIRMATION,
            run_id="run-live",
            session_id="5",
            turn_index=2,
            harness="claude",
        ):
            code, payload = self.payload_from(
                mailbox_cli_guidance.inbox_guidance_from_args,
                self.args(text="Still working.", wait_delivered=True, wait_timeout=0.0),
            )

        self.assertEqual(0, code)
        self.assertTrue(payload["appended"])
        self.assertFalse(payload["delivered"])
        self.assertEqual(
            mailbox_vocabulary.GUIDANCE_STATE_QUEUED, payload["delivery_state"]
        )
        self.assertIsNone(payload["delivery"])
