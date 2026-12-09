"""Closure reserve and mailbox status reporting.

Split from tests/test_asl_core.py."""

from __future__ import annotations

import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    mailbox,
    mailbox_appenders,
    mailbox_constants,
    mailbox_cursors,
    mailbox_leases,
    mailbox_models,
    mailbox_vocabulary,
    plans_snapshot,
    state_status,
    state_status_text,
)
from tests.asl_core_support import ParserAndStateTestsBase
from tests.support import (
    write_plan,
)


class ParserAndStateTests(ParserAndStateTestsBase):
    def test_closure_reserve_cannot_be_consumed_by_non_closure_records(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            question = mailbox_appenders.append_question(
                plan_dir,
                "Which mode?",
                state_dir=state_dir,
                message_id="00000000-0000-4000-8000-000000000001",
                created_at="0001-01-01T00:00:00+00:00",
            )
            resolution_question = mailbox_appenders.append_question(
                plan_dir,
                "Continue?",
                state_dir=state_dir,
                run_id="run-A",
                message_id="00000000-0000-4000-8000-000000000003",
                created_at="0001-01-01T00:00:00+00:00",
            )
            created_at = "0001-01-01T00:00:00+00:00"
            message_id = "00000000-0000-4000-8000-000000000002"
            empty_text_record = {
                "created_at": created_at,
                "id": message_id,
                "kind": mailbox_vocabulary.KIND_GUIDANCE,
                "text": "",
                "version": mailbox_constants.MAILBOX_SCHEMA_VERSION,
            }
            record_overhead = len(
                json.dumps(
                    empty_text_record,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode("utf-8")
                + b"\n"
            )
            # Fill exactly to the ordinary-write cap. Below it sit the
            # guidance-delivery reserve and then the closure/reply reserve, so
            # ordinary records stop short of both.
            ordinary_cap = (
                mailbox_constants.MAILBOX_MAX_BYTES
                - mailbox_constants.MAILBOX_REPLY_RESERVE_BYTES
                - mailbox_constants.MAILBOX_GUIDANCE_DELIVERY_RESERVE_BYTES
            )
            current_size = mailbox.read_mailbox(
                plan_dir, state_dir=state_dir
            ).size_bytes
            mailbox_appenders.append_guidance(
                plan_dir,
                "x" * (ordinary_cap - current_size - record_overhead),
                state_dir=state_dir,
                message_id=message_id,
                created_at=created_at,
            )

            view = mailbox.read_mailbox(plan_dir, state_dir=state_dir)
            self.assertEqual(ordinary_cap, view.size_bytes)
            self.assertFalse(view.full)
            self.assertFalse(view.accepts_questions)
            self.assertTrue(view.accepts_replies)
            self.assertTrue(view.accepts_resolutions)
            self.assertTrue(view.accepts_guidance_deliveries)
            view_payload = view.to_payload()
            self.assertFalse(view_payload["full"])
            self.assertFalse(view_payload["accepts_questions"])
            self.assertTrue(view_payload["accepts_replies"])
            self.assertTrue(view_payload["accepts_resolutions"])
            self.assertTrue(view_payload["accepts_guidance_deliveries"])
            self.assertEqual(
                mailbox_constants.MAILBOX_CLOSURE_RESERVE_BYTES,
                mailbox_constants.MAILBOX_REPLY_RESERVE_BYTES,
            )

            for append in (
                mailbox_appenders.append_guidance,
                mailbox_appenders.append_question,
            ):
                with self.assertRaises(mailbox_models.MailboxError) as raised:
                    append(plan_dir, "one more?", state_dir=state_dir)
                self.assertEqual(
                    mailbox_constants.ERROR_MAILBOX_FULL, raised.exception.reason
                )
            with self.assertRaises(mailbox_models.MailboxError) as raised:
                mailbox_appenders.append_acknowledgement(
                    plan_dir, view.last_seq, state_dir=state_dir
                )
            self.assertEqual(
                mailbox_constants.ERROR_MAILBOX_FULL, raised.exception.reason
            )
            with self.assertRaises(mailbox_models.MailboxError) as raised:
                mailbox_appenders.append_notice(
                    plan_dir,
                    "one more notice",
                    run_id="run-A",
                    session_id="1",
                    turn_index=1,
                    state_dir=state_dir,
                )
            self.assertEqual(
                mailbox_constants.ERROR_MAILBOX_FULL, raised.exception.reason
            )

            # Guidance still owes an honest delivery outcome, so its reserve
            # survives the ordinary-write refusals above.
            delivery = mailbox_appenders.append_guidance_delivery(
                plan_dir,
                message_id,
                delivery_state=mailbox_vocabulary.GUIDANCE_STATE_DEFERRED,
                delivery_reason=mailbox_vocabulary.GUIDANCE_REASON_STALE_TURN,
                channel=mailbox_vocabulary.GUIDANCE_CHANNEL_LIVE,
                state_dir=state_dir,
            )
            self.assertEqual(message_id, delivery.to)

            reply = mailbox_appenders.append_reply(
                plan_dir, question.id, "x", state_dir=state_dir
            )
            self.assertEqual(question.id, reply.to)
            resolution = mailbox_appenders.append_resolution(
                plan_dir,
                resolution_question.id,
                mailbox_vocabulary.RESOLUTION_ACTION_CONTINUE,
                expected_run_id="run-A",
                state_dir=state_dir,
            )
            self.assertEqual(resolution_question.id, resolution.to)

            payload = state_status.status_payload(
                plans_snapshot.inspect_plan(plan_dir), state_dir
            )
            status = payload["mailbox"]
            self.assertFalse(status["full"])
            self.assertFalse(status["accepts_questions"])
            self.assertTrue(status["accepts_replies"])
            self.assertTrue(status["accepts_resolutions"])

            buffer = io.StringIO()
            with redirect_stdout(buffer):
                state_status_text._print_text_status(payload)
            output = buffer.getvalue()
            self.assertIn(
                "Mailbox: active, non-closure writes refused "
                "(replies and resolutions still accepted)",
                output,
            )
            self.assertNotIn("Mailbox: active, full", output)

    def test_status_reports_when_minimal_reply_cannot_land(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            created_at = "0001-01-01T00:00:00+00:00"
            first_question = mailbox_appenders.append_question(
                plan_dir,
                "first?",
                state_dir=state_dir,
                message_id="00000000-0000-4000-8000-000000000001",
                created_at=created_at,
            )
            second_question = mailbox_appenders.append_question(
                plan_dir,
                "second?",
                state_dir=state_dir,
                message_id="00000000-0000-4000-8000-000000000002",
                created_at=created_at,
            )
            reply_id = "00000000-0000-4000-8000-000000000003"
            empty_reply_record = {
                "created_at": created_at,
                "id": reply_id,
                "kind": mailbox_vocabulary.KIND_REPLY,
                "text": "",
                "to": first_question.id,
                "version": mailbox_constants.MAILBOX_SCHEMA_VERSION,
            }
            reply_overhead = len(
                json.dumps(
                    empty_reply_record,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode("utf-8")
                + b"\n"
            )
            target_size = (
                mailbox_constants.MAILBOX_MAX_BYTES
                - mailbox_constants.MAILBOX_MIN_REPLY_BYTES
                + 1
            )
            current_size = mailbox.read_mailbox(
                plan_dir, state_dir=state_dir
            ).size_bytes
            mailbox_appenders.append_reply(
                plan_dir,
                first_question.id,
                "x" * (target_size - current_size - reply_overhead),
                state_dir=state_dir,
                message_id=reply_id,
                created_at=created_at,
            )

            view = mailbox.read_mailbox(plan_dir, state_dir=state_dir)
            self.assertEqual(target_size, view.size_bytes)
            self.assertFalse(view.full)
            self.assertFalse(view.accepts_replies)
            with self.assertRaises(mailbox_models.MailboxError) as raised:
                mailbox_appenders.append_reply(
                    plan_dir, second_question.id, "x", state_dir=state_dir
                )
            self.assertEqual(
                mailbox_constants.ERROR_MAILBOX_FULL, raised.exception.reason
            )

            payload = state_status.status_payload(
                plans_snapshot.inspect_plan(plan_dir), state_dir
            )
            status = payload["mailbox"]
            self.assertFalse(status["full"])
            self.assertFalse(status["accepts_replies"])
            self.assertFalse(status["accepts_resolutions"])
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                state_status_text._print_text_status(payload)
            output = buffer.getvalue()
            self.assertIn("reply and resolution capacity exhausted", output)
            self.assertNotIn("still accepted", output)

    def test_status_payload_surfaces_mailbox_read_error_and_stale_lease(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            mailbox_path = mailbox_cursors.mailbox_path_for_plan(plan_dir, state_dir)
            mailbox_path.parent.mkdir(parents=True)
            mailbox_path.touch()
            mailbox_leases.write_lease(
                plan_dir,
                "00000000-0000-4000-8000-000000000001",
                state_dir=state_dir,
                updated_at="2020-01-01T00:00:00+00:00",
            )

            read_error = mailbox_models.MailboxError(
                mailbox_constants.ERROR_MAILBOX_READ,
                "permission denied",
                path=mailbox_path,
            )
            with mock.patch.object(mailbox, "read_mailbox", side_effect=read_error):
                payload = state_status.status_payload(
                    plans_snapshot.inspect_plan(plan_dir), state_dir
                )

            status = payload["mailbox"]
            self.assertTrue(status["present"])
            self.assertIsNone(status["size_bytes"])
            self.assertIsNone(status["full"])
            self.assertIsNone(status["accepts_questions"])
            self.assertIsNone(status["accepts_replies"])
            self.assertIsNone(status["accepts_resolutions"])
            self.assertIsNone(status["resolutions"])
            self.assertIsNone(status["notices"])
            self.assertIn(mailbox_constants.ERROR_MAILBOX_READ, status["error"])
            self.assertTrue(status["lease_present"])
            self.assertFalse(status["lease_fresh"])
            self.assertEqual("2020-01-01T00:00:00+00:00", status["lease_updated_at"])
            self.assertEqual(mailbox_constants.LEASE_EXPIRED, status["lease_reason"])
            self.assertIsNone(status["lease_error"])
