"""Workspace guard exception tests."""

from __future__ import annotations

from unittest import mock

from agent_session_loop import (
    events,
    harnesses,
    run_control,
    run_coordination_control_drain,
    state,
)
from tests.asl_run_workspace_guard_support import WorkspaceGuardCase
from tests.support import (
    read_jsonl,
)

ASL_TEST_LANE = "integration"


class WorkspaceGuardExceptionTests(WorkspaceGuardCase):
    def test_external_authority_pause_and_action_agree_with_the_guard(self) -> None:
        # The producer's real shape: ``reason`` at the top level, and an
        # ``after`` digest that carries no reason of its own (ASI-153).
        self._assert_external_authority_pause(
            {
                "/tmp/pi-gradle.py": {
                    "reason": "external-write-unclassified",
                    "surface": "backtick-path",
                    "after": {
                        "present": True,
                        "kind": "file",
                        "mtime_ns": 1,
                        "size": 12,
                        "sha256": "a" * 64,
                    },
                }
            }
        )

    def test_recorded_private_var_tmp_row_is_not_a_repository_failure(
        self,
    ) -> None:
        # Verbatim row from run 20260919T111001880618Z-14051, whose pause
        # blamed "repository evidence could not be captured safely" (ASI-153).
        self._assert_external_authority_pause(
            {
                "/private/var/tmp": {
                    "after": {
                        "entry_count": 0,
                        "kind": "directory",
                        "mtime_ns": 1789845003102184572,
                        "present": True,
                        "sha256": (
                            "e3b0c44298fc1c149afbf4c8996fb924"
                            "27ae41e4649b934ca495991b7852b855"
                        ),
                        "size": 64,
                        "truncated": False,
                    },
                    "reason": "external-write-unclassified",
                    "surface": "absolute-path",
                }
            }
        )

    def test_harness_exception_records_scope_violation_and_blocks_rerun(
        self,
    ) -> None:
        target = self.repositories["OAK"] / "README.md"

        def mutate_then_raise(*_args: object, **_kwargs: object) -> None:
            target.write_text("retained unexpected mutation\n", encoding="utf-8")
            raise RuntimeError("synthetic harness crash")

        with (
            mock.patch.object(
                harnesses,
                "run_harness",
                side_effect=mutate_then_raise,
            ),
            self.assertRaisesRegex(RuntimeError, "synthetic harness crash"),
        ):
            self._invoke("exception-run")

        event_path = (
            state.plan_state_dir(self.plan_dir, self.state_dir)
            / events.EVENTS_FILE_NAME
        )
        pause_records = [
            record
            for record in read_jsonl(event_path)
            if record["name"] == events.RUN_PAUSED_EVENT
        ]
        self.assertEqual(1, len(pause_records))
        pause = pause_records[0]["payload"]
        self.assertEqual(
            events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
            pause["reason"],
        )
        guard = pause["details"]["workspace_write_guard"]
        self.assertEqual(
            ["OAK:README.md"],
            guard["violations"][0]["qualified_paths"],
        )
        self.assertIn("snapshot_before", guard)

        with mock.patch.object(
            harnesses,
            "run_harness",
            side_effect=AssertionError("rerun must stop before the harness"),
        ):
            exit_code, payload = self._invoke("blocked-rerun")

        self.assertEqual(1, exit_code)
        self.assertEqual(
            events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
            payload["pause_reason"],
        )
        self.assertEqual([], payload["turns"])

    def test_harness_crash_writes_a_terminal_run_error_record(self) -> None:
        # Before the fix the crash handler re-raised without finishing the
        # run, so state.json kept an unfinished record that every reader
        # reported as abandoned.
        with (
            mock.patch.object(
                harnesses,
                "run_harness",
                side_effect=RuntimeError("synthetic harness crash"),
            ),
            self.assertRaisesRegex(RuntimeError, "synthetic harness crash"),
        ):
            self._invoke("crash-record-run")

        recorded = self._state()
        self.assertIsNotNone(recorded["run_finished_at"])
        self.assertFalse(recorded["ok"])
        self.assertFalse(recorded["paused"])
        self.assertEqual("run-error", recorded["reason"])
        self.assertIn("synthetic harness crash", recorded["error"])
        event_path = (
            state.plan_state_dir(self.plan_dir, self.state_dir)
            / events.EVENTS_FILE_NAME
        )
        finished = [
            record["payload"]
            for record in read_jsonl(event_path)
            if record["name"] == events.RUN_FINISHED_EVENT
        ]
        self.assertEqual(["run-error"], [record["reason"] for record in finished])

    def test_setup_crash_still_stops_the_keyboard_listener(self) -> None:
        # The pre-run control drain sits in setup, outside the loop's crash
        # handler; a raise there used to leave the listener running and the
        # terminal in cbreak mode.
        listener = mock.MagicMock(spec=run_control.RunControlListener)
        listener.state = run_control.RunControlState(current_harness="codex")
        with (
            mock.patch.object(
                run_control.RunControlListener, "for_run", return_value=listener
            ),
            mock.patch.object(
                run_coordination_control_drain,
                "drain_external_control_queue",
                side_effect=OSError("synthetic drain failure"),
            ),
            self.assertRaisesRegex(OSError, "synthetic drain failure"),
        ):
            self._invoke("setup-crash-run")

        listener.start.assert_called_once_with()
        listener.stop.assert_called()
        recorded = self._state()
        self.assertEqual("run-error", recorded["reason"])
        self.assertIsNotNone(recorded["run_finished_at"])
