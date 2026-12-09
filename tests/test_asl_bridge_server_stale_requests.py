"""Bridge stale-request and undecodable control record behavior.

Split from tests/test_asl_bridge_server_replies.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import (
    bridge_protocol,
    control_queue,
    events,
    intervention,
    mailbox_appenders,
    plan_launch,
    state,
)

from .asl_bridge_server_support import (
    REPLY_TEXT,
    RUN_ID,
    _Corpus,
)

ASL_TEST_LANE = "integration"


class BridgeStaleRequestTests(unittest.TestCase):
    def test_stale_token_refuses_a_reply_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, _ = corpus.waiting_plan()
            before = corpus.mailbox_lines(plan_dir)

            with self.assertRaises(bridge_protocol.BridgeError) as caught:
                corpus.session().question_reply(
                    {
                        "plan_dir": str(plan_dir),
                        "operation_id": "op-1",
                        "action_token": "0" * 32,
                        "text": REPLY_TEXT,
                    }
                )

            self.assertEqual(
                intervention.REASON_STALE_ACTION_TOKEN, caught.exception.code
            )
            self.assertTrue(caught.exception.retryable)
            self.assertEqual(before, corpus.mailbox_lines(plan_dir))

    def test_token_from_a_superseded_question_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, _ = corpus.waiting_plan()
            stale_token = corpus.row_for(plan_dir)["action_token"]
            newer = mailbox_appenders.append_question(
                plan_dir, "a newer question", state_dir=corpus.state_root, run_id=RUN_ID
            )
            self.assertTrue(newer.id)

            with self.assertRaises(bridge_protocol.BridgeError) as caught:
                corpus.session().question_reply(
                    {
                        "plan_dir": str(plan_dir),
                        "operation_id": "op-1",
                        "action_token": stale_token,
                        "text": REPLY_TEXT,
                    }
                )

            self.assertEqual(
                intervention.REASON_STALE_ACTION_TOKEN, caught.exception.code
            )

    def test_stale_resume_never_spawns_a_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir = corpus.paused_plan()
            spawned: list[Any] = []

            def _refuse(*args: Any, **kwargs: Any) -> Any:
                spawned.append((args, kwargs))
                raise AssertionError("a stale resume must not spawn")

            original = plan_launch.launch_plan
            plan_launch.launch_plan = _refuse  # type: ignore[assignment]
            try:
                with self.assertRaises(bridge_protocol.BridgeError) as caught:
                    corpus.session().run_resume(
                        {
                            "plan_dir": str(plan_dir),
                            "operation_id": "op-1",
                            "action_token": "0" * 32,
                            "text": REPLY_TEXT,
                        }
                    )
            finally:
                plan_launch.launch_plan = original  # type: ignore[assignment]

            self.assertEqual(
                intervention.REASON_STALE_ACTION_TOKEN, caught.exception.code
            )
            self.assertEqual([], spawned)

    def test_run_id_mismatch_is_refused_even_with_a_matching_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir, _ = corpus.waiting_plan()
            row = corpus.row_for(plan_dir)

            with self.assertRaises(bridge_protocol.BridgeError) as caught:
                corpus.session().run_abort(
                    {
                        "plan_dir": str(plan_dir),
                        "operation_id": "op-1",
                        "action_token": row["action_token"],
                        "run_id": "20990101T000000Z-9",
                    }
                )

            self.assertEqual(intervention.REASON_RUN_MISMATCH, caught.exception.code)

    def test_control_on_a_plan_with_no_active_run_is_refused(self) -> None:
        # The control CLI deliberately accepts these for a future runner; a
        # bridge client acted on a row, so the same request is a bug there.
        with tempfile.TemporaryDirectory() as tmp:
            corpus = _Corpus(Path(tmp))
            plan_dir = corpus.paused_plan()
            row = corpus.row_for(plan_dir)

            with self.assertRaises(bridge_protocol.BridgeError) as caught:
                corpus.session().run_stop_after_current(
                    {
                        "plan_dir": str(plan_dir),
                        "operation_id": "op-1",
                        "action_token": row["action_token"],
                    }
                )

            self.assertEqual(intervention.REASON_NO_ACTIVE_RUN, caught.exception.code)
            self.assertEqual(
                frozenset(),
                intervention.pending_command_ids(plan_dir, state_dir=corpus.state_root),
            )


class UndecodableControlRecordTests(unittest.TestCase):
    # Bytes that are not UTF-8 used to escape as UnicodeDecodeError instead of
    # spoiling only their own line, as a torn line already did.

    def test_a_non_utf8_queue_line_hides_only_itself(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            queue_path = control_queue.queue_path_for_plan(plan_dir, state_dir)
            queue_path.parent.mkdir(parents=True, exist_ok=True)
            queue_path.write_bytes(b'{"id": "\xff"}\n{"id": "kept"}\n')

            self.assertEqual(
                frozenset({"kept"}),
                intervention.pending_command_ids(plan_dir, state_dir=state_dir),
            )

    def test_a_non_utf8_event_line_does_not_hide_a_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            events_path = (
                state.plan_state_dir(plan_dir, state_dir) / events.EVENTS_FILE_NAME
            )
            events_path.parent.mkdir(parents=True, exist_ok=True)
            receipt = json.dumps(
                {
                    "name": events.RUN_CONTROL_EVENT,
                    "payload": {
                        "action": events.RUN_CONTROL_ACTION_COMMAND_OBSERVED,
                        "command_id": "op-1",
                    },
                }
            )
            events_path.write_bytes(b'{"name": "\xff"}\n' + receipt.encode() + b"\n")

            self.assertTrue(
                intervention.command_observed(plan_dir, "op-1", state_dir=state_dir)
            )


if __name__ == "__main__":
    unittest.main()
