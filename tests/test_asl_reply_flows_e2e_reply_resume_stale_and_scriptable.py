"""Subprocess tests for reply resume, races, and stale context."""

from __future__ import annotations

import json
import unittest

import tests.reply_flow_support as rfs
from agent_session_loop import (
    events,
    qna,
    state,
)

ASL_TEST_LANE = "integration"


class EndToEndReplyResumeStaleTests(rfs.EndToEndReplyResumeCase):
    """Subprocess coverage for reply resumes and races."""

    def test_run_with_reply_rejects_stale_paused_context(self) -> None:
        # Plan session 1 is already complete, but the paused state.json still
        # points at session 1 - the reply must be rejected with the stable
        # reply-context-mismatch reason, not silently replayed.
        self._write_plan(statuses=("complete", "pending"))
        plan_state = state.plan_state_dir(self.plan_dir, self.state_dir)
        plan_state.mkdir(parents=True, exist_ok=True)
        last_message_path = self.tmp_path / "last-message.txt"
        last_message_path.write_text(
            "Should we ship now? RUNNER_PAUSE: blocked - need answer\n",
            encoding="utf-8",
        )
        turn = {
            "run_id": "run-stale",
            "turn_index": 1,
            "session_id": "1",
            "session": 1,
            "session_number": 1,
            "harness": "codex",
            "model": "gpt-5",
            "model_source": "flag",
            "effort": None,
            "effort_source": "unresolved",
            "artifact_dir": str(plan_state / "runs" / "run-stale" / "turn-0001"),
            "stdout_path": str(plan_state / "stdout.log"),
            "stderr_path": str(plan_state / "stderr.log"),
            "last_message_path": str(last_message_path),
            "result_path": str(plan_state / "result.json"),
        }
        state_payload = {
            "ok": False,
            "paused": True,
            "reason": "runner-pause",
            "pause_reason": "blocked",
            "pause_message": "blocked on operator answers",
            "pause_details": {"session": 1},
            "details": {"session": 1},
            "run_id": "run-stale",
            "run_dir": str(plan_state / "runs" / "run-stale"),
            "harness": "codex",
            "model": "gpt-5",
            "effort": None,
            "turns": [turn],
        }
        (plan_state / events.STATE_FILE_NAME).write_text(
            json.dumps(state_payload), encoding="utf-8"
        )

        completed, payload = self._run_run(mode="reply-aware", reply=self.REPLY_TEXT)

        self.assertEqual(1, completed.returncode, completed.stderr)
        self.assertFalse(payload["ok"])
        self.assertEqual("run", payload["command"])
        self.assertEqual(qna.REASON_REPLY_CONTEXT_MISMATCH, payload["reason"])
        self.assertEqual("1", payload["details"]["paused_session_id"])
        self.assertEqual("2", payload["details"]["next_pending_id"])
        # The pending session is not advanced when the reply is rejected.
        session_two = (self.plan_dir / "session-2.md").read_text(encoding="utf-8")
        self.assertIn("- **Status**: pending", session_two)

    def test_run_with_empty_reply_returns_stable_empty_reply_reason(
        self,
    ) -> None:
        self._write_plan()
        first_completed, _first_payload = self._run_run(mode="reply-aware")
        self.assertEqual(1, first_completed.returncode, first_completed.stderr)

        completed, payload = self._run_run(mode="reply-aware", reply="   \n  ")

        self.assertEqual(1, completed.returncode, completed.stderr)
        self.assertFalse(payload["ok"])
        self.assertEqual("run", payload["command"])
        self.assertEqual("empty-reply", payload["reason"])
        self.assertFalse(payload["paused"])

    def test_paused_json_payload_exposes_stable_scriptable_keys(self) -> None:
        self._write_plan()

        completed, payload = self._run_run(mode="reply-aware")

        self.assertEqual(1, completed.returncode, completed.stderr)
        # Stable top-level keys the docs publish for scripted consumers.
        for key in (
            "ok",
            "command",
            "paused",
            "pause_reason",
            "pause_message",
            "interactive_help",
            "turns",
            "state_path",
            "events_path",
        ):
            self.assertIn(key, payload)
        self.assertEqual("run", payload["command"])
        self.assertEqual("blocked", payload["pause_reason"])
        # interactive_help is the stable shape that operators script against.
        help_payload = payload["interactive_help"]
        for key in (
            "questions_command",
            "reply_command",
            "session_id",
            "next_pending_id",
            "turn_index",
            "artifact_paths",
            "rendered_prompt",
        ):
            self.assertIn(key, help_payload)
        # Artifact paths reuse qna.artifact_paths_payload so consumers can
        # share the shape across asl questions and asl run pause output.
        artifact_keys = {
            "run_dir",
            "artifact_dir",
            "stdout_path",
            "stderr_path",
            "last_message_path",
            "result_path",
        }
        self.assertEqual(
            artifact_keys,
            set(help_payload["artifact_paths"].keys()),
        )


if __name__ == "__main__":
    unittest.main()
