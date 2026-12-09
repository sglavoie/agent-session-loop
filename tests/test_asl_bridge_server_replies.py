"""Bridge reply, multi-question mutation, and stale-request behavior.

Split from tests/test_asl_bridge_server.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    bridge_protocol,
    intervention,
    mailbox_appenders,
    mailbox_cursors,
    mailbox_vocabulary,
    redirect_store_vocab,
)

from .asl_bridge_server_support import (
    REPLY_TEXT,
    _Corpus,
)

ASL_TEST_LANE = "integration"


class BridgeReplyTests(unittest.TestCase):
    def test_reply_consumes_an_in_turn_input_wait_question(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, question_id = corpus.input_wait_plan()
            row = corpus.row_for(plan_dir)

            result = corpus.session().question_reply(
                {
                    "plan_dir": str(plan_dir),
                    "operation_id": "op-input-wait",
                    "action_token": row["action_token"],
                    "text": REPLY_TEXT,
                }
            )

            self.assertEqual("awaiting-reply", row["phase"])
            self.assertEqual(question_id, row["question"]["question_id"])
            self.assertIn(intervention.ACTION_REPLY, row["actions"])
            self.assertEqual(bridge_protocol.OPERATION_ACCEPTED, result["status"])
            self.assertEqual(question_id, result["question_id"])

    def test_reply_appends_through_the_shared_service_and_returns_a_receipt(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, question_id = corpus.waiting_plan()
            row = corpus.row_for(plan_dir)
            session = corpus.session()

            result = session.question_reply(
                {
                    "plan_dir": str(plan_dir),
                    "operation_id": "op-1",
                    "action_token": row["action_token"],
                    "text": REPLY_TEXT,
                }
            )

            self.assertEqual(bridge_protocol.OPERATION_ACCEPTED, result["status"])
            self.assertEqual(question_id, result["question_id"])
            replies = [
                line
                for line in corpus.mailbox_lines(plan_dir)
                if line["kind"] == mailbox_vocabulary.KIND_REPLY
            ]
            self.assertEqual(1, len(replies))
            self.assertEqual(REPLY_TEXT, replies[0]["text"])
            # The lease is the service's, not the CLI's: a bridge reply must
            # leave the same supervisor evidence the mailbox CLI leaves.
            self.assertTrue(
                mailbox_cursors.lease_path_for_plan(
                    plan_dir, corpus.state_root
                ).exists()
            )

    def test_reply_text_never_appears_in_the_response_or_the_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, _ = corpus.waiting_plan()
            row = corpus.row_for(plan_dir)
            session = corpus.session()

            result = session.question_reply(
                {
                    "plan_dir": str(plan_dir),
                    "operation_id": "op-1",
                    "action_token": row["action_token"],
                    "text": REPLY_TEXT,
                }
            )
            mailbox_appenders.append_receipt(
                plan_dir,
                row["question"]["question_id"],
                result["closure_id"],
                state_dir=corpus.state_root,
            )
            updates = session.poll_operations()

            self.assertEqual(1, len(updates))
            self.assertNotIn(REPLY_TEXT, json.dumps(result))
            self.assertNotIn(REPLY_TEXT, json.dumps(updates))
            self.assertNotIn(REPLY_TEXT, json.dumps(corpus.snapshot()))

    def test_an_identical_retry_replays_the_stored_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, _ = corpus.waiting_plan()
            row = corpus.row_for(plan_dir)
            session = corpus.session()
            params = {
                "plan_dir": str(plan_dir),
                "operation_id": "op-1",
                "action_token": row["action_token"],
                "text": REPLY_TEXT,
            }

            first = session.question_reply(params)
            # The landed reply moved the token; the retry still replays.
            again = session.question_reply(params | {"action_token": "0" * 32})

            self.assertEqual(first, again)
            replies = [
                line
                for line in corpus.mailbox_lines(plan_dir)
                if line["kind"] == mailbox_vocabulary.KIND_REPLY
            ]
            self.assertEqual(1, len(replies))

    def test_a_reused_operation_id_for_another_request_is_refused(self) -> None:
        """Answering a different request with the old receipt drops it silently."""
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, _ = corpus.waiting_plan()
            row = corpus.row_for(plan_dir)
            session = corpus.session()
            params = {
                "plan_dir": str(plan_dir),
                "operation_id": "op-1",
                "action_token": row["action_token"],
                "text": REPLY_TEXT,
            }
            session.question_reply(params)

            refusals = {}
            for label, call in (
                (
                    "text",
                    lambda: session.question_reply(params | {"text": "other words"}),
                ),
                (
                    "method",
                    lambda: session.question_resolve(params | {"action": "continue"}),
                ),
                (
                    "plan",
                    lambda: session.question_reply(
                        params | {"plan_dir": str(plan_dir.parent / "elsewhere")}
                    ),
                ),
            ):
                with self.assertRaises(bridge_protocol.BridgeError) as caught:
                    call()
                refusals[label] = caught.exception

            replies = [
                line
                for line in corpus.mailbox_lines(plan_dir)
                if line["kind"] == mailbox_vocabulary.KIND_REPLY
            ]

        self.assertEqual(1, len(replies))
        for label, error in refusals.items():
            with self.subTest(changed=label):
                self.assertEqual(bridge_protocol.ERROR_INVALID_REQUEST, error.code)
                self.assertFalse(error.retryable)
                self.assertEqual(
                    redirect_store_vocab.ERROR_REPLAY_CONFLICT,
                    error.details["reason"],
                )
                self.assertEqual("op-1", error.details["operation_id"])
                self.assertNotIn(REPLY_TEXT, json.dumps(error.details))
        self.assertEqual(
            redirect_store_vocab.CONFLICT_FEEDBACK, refusals["text"].details["conflict"]
        )
        self.assertEqual(
            redirect_store_vocab.CONFLICT_TARGET, refusals["method"].details["conflict"]
        )
        self.assertEqual(
            redirect_store_vocab.CONFLICT_TARGET, refusals["plan"].details["conflict"]
        )

    def test_receipt_settles_the_operation_as_consumed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, question_id = corpus.waiting_plan()
            row = corpus.row_for(plan_dir)
            session = corpus.session()
            result = session.question_reply(
                {
                    "plan_dir": str(plan_dir),
                    "operation_id": "op-1",
                    "action_token": row["action_token"],
                    "text": REPLY_TEXT,
                }
            )

            self.assertEqual([], session.poll_operations())
            mailbox_appenders.append_receipt(
                plan_dir,
                question_id,
                result["closure_id"],
                state_dir=corpus.state_root,
            )
            updates = session.poll_operations()

            self.assertEqual(
                bridge_protocol.EVENT_OPERATION_UPDATED, updates[0]["event"]
            )
            self.assertEqual(
                bridge_protocol.OPERATION_CONSUMED, updates[0]["data"]["status"]
            )
            self.assertEqual("op-1", updates[0]["data"]["operation_id"])
            self.assertEqual([], session.poll_operations())

    def test_resolution_closes_the_question_without_a_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, _ = corpus.waiting_plan()
            row = corpus.row_for(plan_dir)

            result = corpus.session().question_resolve(
                {
                    "plan_dir": str(plan_dir),
                    "operation_id": "op-2",
                    "action_token": row["action_token"],
                    "action": "continue",
                }
            )

            self.assertEqual(bridge_protocol.OPERATION_ACCEPTED, result["status"])
            kinds = [line["kind"] for line in corpus.mailbox_lines(plan_dir)]
            self.assertIn(mailbox_vocabulary.KIND_RESOLUTION, kinds)
            self.assertNotIn(mailbox_vocabulary.KIND_REPLY, kinds)

    def test_empty_reply_is_refused_before_any_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, _ = corpus.waiting_plan()
            row = corpus.row_for(plan_dir)
            before = corpus.mailbox_lines(plan_dir)

            with self.assertRaises(bridge_protocol.BridgeError) as caught:
                corpus.session().question_reply(
                    {
                        "plan_dir": str(plan_dir),
                        "operation_id": "op-3",
                        "action_token": row["action_token"],
                        "text": "   ",
                    }
                )

            self.assertEqual(intervention.REASON_EMPTY_TEXT, caught.exception.code)
            self.assertEqual(before, corpus.mailbox_lines(plan_dir))
