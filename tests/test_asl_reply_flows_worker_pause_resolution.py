"""Worker-owned pause resolution tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tests.reply_flow_support as rfs
from agent_session_loop import (
    events,
    harnesses,
    mailbox,
    mailbox_appenders,
    mailbox_leases,
    mailbox_vocabulary,
    run_coordination_mailbox_question,
    run_coordination_mailbox_wait,
    state,
)
from tests.support import (
    init_git_repo,
    read_jsonl,
    write_plan,
)

ASL_TEST_LANE = "integration"


class WorkerPauseResolutionFlowTests(rfs.ReplyResumeFlowCase):
    """Pause resolutions owned by the worker."""

    def test_worker_pause_resolution_bypasses_duplicate_runner_wait(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            init_git_repo(tmp_dir)
            plan_dir = tmp_dir / "plan"
            state_dir = tmp_dir / "state"
            write_plan(plan_dir, ("pending",))
            mailbox_appenders.append_guidance(
                plan_dir,
                "Supervision is active.",
                state_dir=state_dir,
            )
            mailbox_leases.write_lease(
                plan_dir,
                "00000000-0000-0000-0000-000000000063",
                state_dir=state_dir,
            )
            sensitive_note = "worker pause note must remain in the mailbox"
            calls = 0

            def fake_run_harness(name, **kwargs):
                nonlocal calls
                calls += 1
                plan_state = state.plan_state_dir(plan_dir, state_dir)
                state_payload = json.loads(
                    (plan_state / events.STATE_FILE_NAME).read_text(encoding="utf-8")
                )
                active_turn = state_payload["active_turn"]
                question = mailbox_appenders.append_question(
                    plan_dir,
                    "Pause this worker ask?",
                    state_dir=state_dir,
                    run_id=active_turn["run_id"],
                    session_id=active_turn["session_id"],
                    turn_index=active_turn["turn_index"],
                    waiter_origin=mailbox_vocabulary.WAITER_ORIGIN_WORKER,
                )
                mailbox_appenders.append_resolution(
                    plan_dir,
                    question.id,
                    mailbox_vocabulary.RESOLUTION_ACTION_PAUSE,
                    expected_run_id=active_turn["run_id"],
                    note=sensitive_note,
                    state_dir=state_dir,
                )
                return harnesses.HarnessResult(
                    name=name,
                    argv=[name, kwargs["prompt"]],
                    returncode=0,
                    stdout="worker ask was paused\n",
                    stderr="",
                    last_message=(
                        "Runner status: paused\n"
                        "RUNNER_PAUSE: blocked - supervisor requested a pause\n"
                    ),
                )

            args = self._build_args(
                plan_dir,
                state_dir,
                reply=None,
                cwd=tmp_dir,
            )
            with (
                mock.patch.object(
                    harnesses,
                    "run_harness",
                    side_effect=fake_run_harness,
                ),
                mock.patch.object(
                    run_coordination_mailbox_wait,
                    "prepare_mailbox_reply_wait",
                    side_effect=AssertionError(
                        "a correlated worker pause must not publish a second question"
                    ),
                ) as prepare_wait,
            ):
                code, out, _err = self._run_capture(args)

            self.assertEqual(1, calls)
            self.assertEqual(1, code, out)
            prepare_wait.assert_not_called()
            payload = json.loads(out)
            self.assertTrue(payload["paused"])
            self.assertEqual("blocked", payload["pause_reason"])
            self.assertEqual(
                "blocked - supervisor requested a pause",
                payload["pause_message"],
            )
            correlation = payload["pause_details"]["mailbox_resolution"]
            self.assertEqual(
                mailbox_vocabulary.WAITER_ORIGIN_WORKER, correlation["waiter_origin"]
            )
            self.assertEqual("pause", correlation["action"])
            self.assertEqual(len(sensitive_note), correlation["note_length"])
            [remediation] = payload["action_required"]["remediation"]
            self.assertIn("closed the mailbox question", remediation["message"])
            self.assertIn("--resume --reply-stdin", remediation["message"])
            self.assertIn(f"--state-dir {state_dir}", remediation["message"])
            self.assertNotIn("waiting_for_reply", payload)

            view = mailbox.read_mailbox(plan_dir, state_dir=state_dir)
            questions = [
                message
                for message in view.messages
                if message.kind == mailbox_vocabulary.KIND_QUESTION
            ]
            self.assertEqual(1, len(questions))
            self.assertEqual(
                mailbox_vocabulary.WAITER_ORIGIN_WORKER, questions[0].waiter_origin
            )
            plan_state = state.plan_state_dir(plan_dir, state_dir)
            records = read_jsonl(plan_state / events.EVENTS_FILE_NAME)
            wait_events = [
                record
                for record in records
                if record.get("name") == events.MAILBOX_EVENT
                and record.get("payload", {}).get("action")
                in {
                    events.MAILBOX_ACTION_WAIT_STARTED,
                    events.MAILBOX_ACTION_WAIT_CLEARED,
                }
            ]
            self.assertEqual([], wait_events, records)
            self.assertNotIn(sensitive_note, json.dumps(payload))
            self.assertNotIn(sensitive_note, json.dumps(records))

    def test_worker_pause_correlation_rejects_stale_ownership(self) -> None:
        cases = (
            (
                "exact",
                "run-current",
                "1",
                3,
                mailbox_vocabulary.WAITER_ORIGIN_WORKER,
                True,
            ),
            (
                "other-run",
                "run-old",
                "1",
                3,
                mailbox_vocabulary.WAITER_ORIGIN_WORKER,
                False,
            ),
            (
                "other-session",
                "run-current",
                "2",
                3,
                mailbox_vocabulary.WAITER_ORIGIN_WORKER,
                False,
            ),
            (
                "other-turn",
                "run-current",
                "1",
                2,
                mailbox_vocabulary.WAITER_ORIGIN_WORKER,
                False,
            ),
            (
                "runner-origin",
                "run-current",
                "1",
                3,
                mailbox_vocabulary.WAITER_ORIGIN_RUNNER,
                False,
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for (
                name,
                question_run_id,
                question_session_id,
                question_turn_index,
                waiter_origin,
                should_match,
            ) in cases:
                with self.subTest(name=name):
                    plan_dir = tmp_dir / name / "plan"
                    state_dir = tmp_dir / name / "state"
                    plan_dir.mkdir(parents=True)
                    question = mailbox_appenders.append_question(
                        plan_dir,
                        "Pause?",
                        state_dir=state_dir,
                        run_id=question_run_id,
                        session_id=question_session_id,
                        turn_index=question_turn_index,
                        waiter_origin=waiter_origin,
                    )
                    resolution = mailbox_appenders.append_resolution(
                        plan_dir,
                        question.id,
                        mailbox_vocabulary.RESOLUTION_ACTION_PAUSE,
                        expected_run_id=question_run_id,
                        state_dir=state_dir,
                    )

                    pauses = run_coordination_mailbox_question
                    matched = pauses.worker_pause_resolution_for_turn(
                        plan_dir=plan_dir,
                        state_dir_arg=str(state_dir),
                        run_id="run-current",
                        session_id="1",
                        turn_index=3,
                    )

                    if should_match:
                        self.assertEqual(resolution, matched)
                    else:
                        self.assertIsNone(matched)


if __name__ == "__main__":
    unittest.main()
