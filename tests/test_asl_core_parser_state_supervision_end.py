"""Mailbox bounds and supervision-end records.

Split from tests/test_asl_core.py."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from agent_session_loop import (
    mailbox,
    mailbox_appenders,
    mailbox_constants,
    mailbox_cursors,
    mailbox_models,
    mailbox_vocabulary,
    plans_snapshot,
    state_status,
)
from tests.asl_core_support import ParserAndStateTestsBase
from tests.support import (
    write_plan,
)


class ParserAndStateTests(ParserAndStateTestsBase):
    def test_status_payload_surfaces_exhausted_and_malformed_mailboxes(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            created_at = "0001-01-01T00:00:00+00:00"
            question_id = "00000000-0000-4000-8000-000000000001"
            reply_id = "00000000-0000-4000-8000-000000000002"
            question = mailbox_appenders.append_question(
                plan_dir,
                "x",
                state_dir=state_dir,
                message_id=question_id,
                created_at=created_at,
            )
            empty_text_record = {
                "created_at": created_at,
                "id": reply_id,
                "kind": mailbox_vocabulary.KIND_REPLY,
                "text": "",
                "to": question.id,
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
            target_size = (
                mailbox_constants.MAILBOX_MAX_BYTES
                - mailbox_constants.MAILBOX_MIN_APPEND_BYTES
                + 1
            )
            current_size = mailbox.read_mailbox(
                plan_dir, state_dir=state_dir
            ).size_bytes
            mailbox_appenders.append_reply(
                plan_dir,
                question.id,
                "x" * (target_size - current_size - record_overhead),
                state_dir=state_dir,
                message_id=reply_id,
                created_at=created_at,
            )

            exhausted_view = mailbox.read_mailbox(
                plan_dir,
                state_dir=state_dir,
            )
            self.assertEqual(target_size, exhausted_view.size_bytes)
            self.assertTrue(exhausted_view.full)
            self.assertFalse(exhausted_view.accepts_questions)
            self.assertFalse(exhausted_view.accepts_replies)
            for append in (
                mailbox_appenders.append_guidance,
                mailbox_appenders.append_question,
            ):
                with self.assertRaises(mailbox_models.MailboxError) as raised:
                    append(plan_dir, "x", state_dir=state_dir)
                self.assertEqual(
                    mailbox_constants.ERROR_MAILBOX_FULL,
                    raised.exception.reason,
                )

            full_payload = state_status.status_payload(
                plans_snapshot.inspect_plan(plan_dir), state_dir
            )

            full_status = full_payload["mailbox"]
            self.assertTrue(full_status["full"])
            self.assertFalse(full_status["accepts_questions"])
            self.assertFalse(full_status["accepts_replies"])
            self.assertFalse(full_status["accepts_resolutions"])
            self.assertEqual(target_size, full_status["size_bytes"])
            self.assertEqual(
                mailbox_constants.MAILBOX_MAX_BYTES,
                full_status["max_bytes"],
            )

            mailbox_path = mailbox_cursors.mailbox_path_for_plan(plan_dir, state_dir)
            mailbox_path.write_text("not-json\n", encoding="utf-8")
            lease_path = mailbox_cursors.lease_path_for_plan(plan_dir, state_dir)
            lease_path.write_text("not-json\n", encoding="utf-8")

            malformed_payload = state_status.status_payload(
                plans_snapshot.inspect_plan(plan_dir), state_dir
            )

            malformed = malformed_payload["mailbox"]
            self.assertTrue(malformed["present"])
            self.assertEqual(1, malformed["last_seq"])
            self.assertEqual(1, malformed["rejected_records"])
            self.assertIn("rejected mailbox record", malformed["error"])
            self.assertTrue(malformed["lease_present"])
            self.assertFalse(malformed["lease_fresh"])
            self.assertEqual(
                mailbox_constants.LEASE_INVALID_SIZE, malformed["lease_reason"]
            )
            self.assertEqual(
                mailbox_constants.LEASE_INVALID_SIZE, malformed["lease_error"]
            )

    def test_oversized_integer_line_is_rejected_and_append_continues(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            mailbox_path = mailbox_cursors.mailbox_path_for_plan(plan_dir, state_dir)
            mailbox_path.parent.mkdir(parents=True, exist_ok=True)
            hostile_line = '{"upto": ' + "1" * 5000 + "}\n"
            mailbox_path.write_text(hostile_line, encoding="utf-8")

            view = mailbox.read_mailbox(plan_dir, state_dir=state_dir)

            self.assertEqual(1, view.last_seq)
            self.assertEqual((), view.messages)
            self.assertEqual(1, len(view.rejected))
            self.assertEqual(
                mailbox_constants.REJECT_INVALID_JSON, view.rejected[0].reason
            )
            question = mailbox_appenders.append_question(
                plan_dir,
                "post-hostile append",
                state_dir=state_dir,
                run_id="run-check",
            )
            updated = mailbox.read_mailbox(plan_dir, state_dir=state_dir)
            self.assertEqual(2, updated.last_seq)
            self.assertEqual((question,), updated.messages)
            self.assertEqual(1, len(updated.rejected))

    def test_oversized_turn_index_raises_mailbox_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))

            with self.assertRaises(mailbox_models.MailboxError) as raised:
                mailbox_appenders.append_question(
                    plan_dir,
                    "question",
                    state_dir=state_dir,
                    run_id="run-check",
                    session_id="1",
                    turn_index=10**5000,
                    waiter_origin=mailbox_vocabulary.WAITER_ORIGIN_WORKER,
                )

            self.assertEqual(
                mailbox_constants.REJECT_INVALID_TURN_INDEX,
                raised.exception.reason,
            )
            self.assertFalse(
                mailbox_cursors.mailbox_path_for_plan(plan_dir, state_dir).exists()
            )

    def test_oversized_acknowledgement_raises_mailbox_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))

            with self.assertRaises(mailbox_models.MailboxError) as raised:
                mailbox_appenders.append_acknowledgement(
                    plan_dir,
                    10**5000,
                    state_dir=state_dir,
                )

            self.assertEqual(
                mailbox_constants.REJECT_INVALID_ACKNOWLEDGEMENT,
                raised.exception.reason,
            )
            self.assertFalse(
                mailbox_cursors.mailbox_path_for_plan(plan_dir, state_dir).exists()
            )
