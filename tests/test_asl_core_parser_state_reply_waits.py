"""Reply-wait status projection, runner state payloads, and the progress journal.

Split from tests/test_asl_core.py."""

from __future__ import annotations

import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from agent_session_loop import (
    events,
    pause_policy,
    plans_snapshot,
    state,
    state_locks,
    state_payloads,
    state_status,
    state_status_text,
)
from tests.asl_core_support import ParserAndStateTestsBase
from tests.support import (
    write_plan,
)


class ParserAndStateTests(ParserAndStateTestsBase):
    def test_status_projects_waiting_for_reply_without_hiding_pause_state(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            plan_state = state.plan_state_dir(plan_dir, state_dir)
            plan_state.mkdir(parents=True)
            waiting = {
                "question_id": "question-1",
                "session": 1,
                "session_id": "1",
                "turn_index": 2,
                "started_at": "2026-07-24T12:00:00+00:00",
                "base_deadline": "2026-07-24T12:05:00+00:00",
                "hard_deadline": "2026-07-24T12:15:00+00:00",
                "last_lease_activity_at": "2026-07-24T12:01:00+00:00",
            }
            (plan_state / events.STATE_FILE_NAME).write_text(
                json.dumps(
                    {
                        "run_id": "run-1",
                        "paused": True,
                        "reason": "blocked",
                        # The runner persists this block alongside every pause;
                        # it is what keeps the pause legible after the
                        # abandonment backfill rewrites the top-level reason.
                        "pause_policy": pause_policy.classify_pause("blocked"),
                        "run_started_at": "2026-07-24T11:59:00+00:00",
                        "run_finished_at": None,
                        "waiting_for_reply": waiting,
                    }
                ),
                encoding="utf-8",
            )

            payload = state_status.status_payload(
                plans_snapshot.inspect_plan(plan_dir), state_dir
            )

            self.assertEqual(waiting, payload["waiting_for_reply"])
            self.assertEqual(waiting, payload["runner_state"]["waiting_for_reply"])
            self.assertEqual(
                state_payloads.WAITING_FOR_REPLY_STATUS_EXPIRED,
                payload["waiting_for_reply_status"],
            )
            self.assertTrue(payload["runner_state"]["paused"])
            self.assertEqual(
                "blocked", payload["runner_state"]["pause_policy"]["reason"]
            )
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                state_status_text._print_text_status(payload)
            output = buffer.getvalue()
            self.assertIn("Mailbox: disabled", output)
            self.assertIn(
                "Waiting for reply: question question-1 session 1 turn 2",
                output,
            )
            self.assertIn(
                "Deadlines: base "
                + state_status_text._when("2026-07-24T12:05:00+00:00")
                + ", hard "
                + state_status_text._when("2026-07-24T12:15:00+00:00"),
                output,
            )

    def test_status_projects_live_waiting_as_nonterminal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            plan_state = state.plan_state_dir(plan_dir, state_dir)
            plan_state.mkdir(parents=True)
            waiting = {
                "question_id": "question-1",
                "session": 1,
                "session_id": "1",
                "turn_index": 2,
                "started_at": "2999-07-24T12:00:00+00:00",
                "base_deadline": "2999-07-24T12:05:00+00:00",
                "hard_deadline": "2999-07-24T12:15:00+00:00",
                "last_lease_activity_at": None,
            }
            (plan_state / events.STATE_FILE_NAME).write_text(
                json.dumps(
                    {
                        "run_id": "run-1",
                        "ok": True,
                        "paused": False,
                        "reason": "",
                        "run_started_at": "2026-07-24T11:59:00+00:00",
                        "run_finished_at": None,
                        "waiting_for_reply": waiting,
                    }
                ),
                encoding="utf-8",
            )
            lock_info = state_locks.acquire_lock(plan_dir, state_dir)

            try:
                payload = state_status.status_payload(
                    plans_snapshot.inspect_plan(plan_dir),
                    state_dir,
                )
            finally:
                state_locks.release_lock(plan_dir, state_dir)

            self.assertEqual(waiting, payload["waiting_for_reply"])
            self.assertEqual(waiting, payload["runner_state"]["waiting_for_reply"])
            self.assertTrue(lock_info.active)
            self.assertEqual(
                state_payloads.WAITING_FOR_REPLY_STATUS_LIVE,
                payload["waiting_for_reply_status"],
            )
            self.assertTrue(payload["runner_state"]["ok"])
            self.assertFalse(payload["runner_state"]["paused"])
            self.assertIsNone(payload["runner_state"]["pause_policy"])

    def test_runner_state_payload_requires_explicit_lock_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / events.STATE_FILE_NAME
            state_path.write_text(
                json.dumps(
                    {
                        "waiting_for_reply": {
                            "hard_deadline": "2999-07-24T12:15:00+00:00",
                        }
                    }
                ),
                encoding="utf-8",
            )

            # Bound dynamically because the assertion is about runtime argument
            # binding, which a static signature check rejects before it runs.
            payload_builder: Any = state_payloads._runner_state_payload
            with self.assertRaisesRegex(TypeError, "lock_info"):
                payload_builder(state_path)

            payload = state_payloads._runner_state_payload(
                state_path,
                lock_info=None,
            )
            self.assertEqual(
                state_payloads.WAITING_FOR_REPLY_STATUS_EXPIRED,
                payload["waiting_for_reply_status"],
            )

    def test_runner_state_payload_reports_an_over_nested_state_file(self) -> None:
        # The decoder raises RecursionError, not a ValueError, for this; it
        # used to escape and crash `asl status --json`.
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / events.STATE_FILE_NAME
            state_path.write_text("[" * 1_000_000, encoding="utf-8")

            payload = state_payloads._runner_state_payload(state_path, lock_info=None)

            self.assertTrue(payload["present"])
            self.assertTrue(payload["error"])

    def test_runner_state_payload_exposes_review_harness(self) -> None:
        # `asl control stop-after-current` reports whether the stop also
        # prevents a pending review, which it can only know from the run's
        # configured review harness.
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / events.STATE_FILE_NAME
            state_path.write_text(
                json.dumps(
                    {
                        "run_id": "run-1",
                        "harness": "codex",
                        "run_config": {"review_harness": "claude"},
                    }
                ),
                encoding="utf-8",
            )

            payload = state_payloads._runner_state_payload(
                state_path, lock_info=self._active_lock()
            )

            self.assertEqual("codex", payload["harness"])
            self.assertEqual("claude", payload["review_harness"])

            state_path.write_text(
                json.dumps({"run_id": "run-1", "harness": "codex"}),
                encoding="utf-8",
            )
            without_review = state_payloads._runner_state_payload(
                state_path, lock_info=self._active_lock()
            )
            self.assertIsNone(without_review["review_harness"])

    def test_runner_state_payload_exposes_finalization_and_control(self) -> None:
        # A supervisor reading a run that holds the lock with no turn in flight
        # needs both: the phase says the run is working, and `control` is the
        # only record of the request that ended it.
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / events.STATE_FILE_NAME
            finalization = {
                "run_id": "run-1",
                "phase": "assurance-audit",
                "elapsed_seconds": 42.0,
                "cancellable": True,
            }
            state_path.write_text(
                json.dumps(
                    {
                        "run_id": "run-1",
                        "harness": "codex",
                        "active_finalization": finalization,
                        "control": {"last_action": "finalization-abort-honored"},
                    }
                ),
                encoding="utf-8",
            )

            payload = state_payloads._runner_state_payload(
                state_path, lock_info=self._active_lock()
            )

            self.assertEqual(finalization, payload["active_finalization"])
            self.assertEqual(
                "finalization-abort-honored", payload["control"]["last_action"]
            )

            state_path.write_text(json.dumps({"run_id": "run-1"}), encoding="utf-8")
            without = state_payloads._runner_state_payload(
                state_path, lock_info=self._active_lock()
            )
            self.assertIsNone(without["active_finalization"])
            self.assertIsNone(without["control"])
