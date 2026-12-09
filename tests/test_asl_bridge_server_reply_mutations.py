"""Bridge multi-question mutation behavior.

Split from tests/test_asl_bridge_server_replies.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    bridge_protocol,
    intervention,
    mailbox_vocabulary,
)

from .asl_bridge_server_support import (
    REPLY_TEXT,
    _Corpus,
)

ASL_TEST_LANE = "integration"


class BridgeMultipleQuestionMutationTests(unittest.TestCase):
    """Closing several open questions on one run, in the operator's own order."""

    def test_reply_targets_the_explicitly_selected_non_primary_question(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, primary_id, second_id = corpus.two_question_plan()
            row = corpus.row_for(plan_dir)

            result = corpus.session().question_reply(
                {
                    "plan_dir": str(plan_dir),
                    "operation_id": "op-second",
                    "action_token": row["action_token"],
                    "question_id": second_id,
                    "text": REPLY_TEXT,
                }
            )

            self.assertEqual(bridge_protocol.OPERATION_ACCEPTED, result["status"])
            self.assertEqual(second_id, result["question_id"])
            replies = [
                line
                for line in corpus.mailbox_lines(plan_dir)
                if line["kind"] == mailbox_vocabulary.KIND_REPLY
            ]
            self.assertEqual([second_id], [line["to"] for line in replies])
            self.assertEqual(
                (primary_id,),
                intervention.unanswered_question_ids(
                    plan_dir, state_dir=corpus.state_root
                ),
            )

    def test_a_question_that_is_not_open_is_still_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, _, _ = corpus.two_question_plan()
            row = corpus.row_for(plan_dir)
            before = corpus.mailbox_lines(plan_dir)

            with self.assertRaises(bridge_protocol.BridgeError) as caught:
                corpus.session().question_reply(
                    {
                        "plan_dir": str(plan_dir),
                        "operation_id": "op-unknown",
                        "action_token": row["action_token"],
                        "question_id": "00000000-0000-4000-8000-000000000000",
                        "text": REPLY_TEXT,
                    }
                )

            self.assertEqual(
                intervention.REASON_QUESTION_MISMATCH, caught.exception.code
            )
            self.assertEqual(before, corpus.mailbox_lines(plan_dir))

    def test_the_first_closure_invalidates_the_token_the_second_one_needs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, primary_id, second_id = corpus.two_question_plan()
            stale_token = corpus.row_for(plan_dir)["action_token"]
            session = corpus.session()
            session.question_reply(
                {
                    "plan_dir": str(plan_dir),
                    "operation_id": "op-second",
                    "action_token": stale_token,
                    "question_id": second_id,
                    "text": REPLY_TEXT,
                }
            )

            with self.assertRaises(bridge_protocol.BridgeError) as caught:
                session.question_resolve(
                    {
                        "plan_dir": str(plan_dir),
                        "operation_id": "op-primary",
                        "action_token": stale_token,
                        "question_id": primary_id,
                        "action": "continue",
                    }
                )

            self.assertEqual(
                intervention.REASON_STALE_ACTION_TOKEN, caught.exception.code
            )

    def test_two_questions_close_sequentially_against_refreshed_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, primary_id, second_id = corpus.two_question_plan()
            session = corpus.session()

            first = session.question_reply(
                {
                    "plan_dir": str(plan_dir),
                    "operation_id": "op-second",
                    "action_token": corpus.row_for(plan_dir)["action_token"],
                    "question_id": second_id,
                    "text": REPLY_TEXT,
                }
            )
            second = session.question_resolve(
                {
                    "plan_dir": str(plan_dir),
                    "operation_id": "op-primary",
                    "action_token": corpus.row_for(plan_dir)["action_token"],
                    "question_id": primary_id,
                    "action": "continue",
                }
            )

            self.assertEqual(bridge_protocol.OPERATION_ACCEPTED, first["status"])
            self.assertEqual(bridge_protocol.OPERATION_ACCEPTED, second["status"])
            self.assertEqual(second_id, first["question_id"])
            self.assertEqual(primary_id, second["question_id"])
            closures = {
                line["kind"]: line["to"]
                for line in corpus.mailbox_lines(plan_dir)
                if line["kind"]
                in (mailbox_vocabulary.KIND_REPLY, mailbox_vocabulary.KIND_RESOLUTION)
            }
            self.assertEqual(
                {
                    mailbox_vocabulary.KIND_REPLY: second_id,
                    mailbox_vocabulary.KIND_RESOLUTION: primary_id,
                },
                closures,
            )
            self.assertEqual(
                (),
                intervention.unanswered_question_ids(
                    plan_dir, state_dir=corpus.state_root
                ),
            )
