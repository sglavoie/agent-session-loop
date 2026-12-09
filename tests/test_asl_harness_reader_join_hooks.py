"""Harness reader joins and hooks."""

from __future__ import annotations

import stat
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    clock,
    harnesses,
    run_commit,
    run_persistence,
    run_reporting,
)
from tests.harness_integration_support import _PythonScriptCopilotAdapter
from tests.support import (
    assert_marked_pids_alive,
    kill_marked_pids,
    write_process_tree_scripts,
)

ASL_TEST_LANE = "integration"


class HarnessReaderJoinAndHookTests(unittest.TestCase):
    """Direct adapter-run tests for bounded reader joins and observation hooks."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_dir = Path(tmp.name)

    def _write_executable(self, name: str, source: str) -> Path:
        path = self.tmp_dir / name
        path.write_text(source, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def test_sixty_thousand_stream_lines_keep_exact_logs_and_bounded_writes(
        self,
    ) -> None:
        line_count = 30_000
        fake_harness = self._write_executable(
            "fake-copilot-burst",
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import sys, threading",
                    f"line_count = {line_count}",
                    "def emit(stream, prefix):",
                    "    for index in range(line_count):",
                    "        stream.write(f'{prefix}-{index:05d}\\n')",
                    "    stream.flush()",
                    "threads = [",
                    "    threading.Thread(target=emit, args=(sys.stdout, 'out')) ,",
                    "    threading.Thread(target=emit, args=(sys.stderr, 'err')) ,",
                    "]",
                    "for thread in threads:",
                    "    thread.start()",
                    "for thread in threads:",
                    "    thread.join()",
                    "",
                ]
            ),
        )
        state_path = self.tmp_dir / "state.json"
        event_path = self.tmp_dir / "events.jsonl"
        started_at = clock.isoformat(clock.utc_now())
        payload: dict[str, Any] = {"state_path": str(state_path)}
        active_turn = {
            "run_id": "run-burst",
            "turn_index": 1,
            "session": 1,
            "session_id": "1",
            "total_sessions": 1,
            "harness": "copilot",
            "artifact_dir": str(self.tmp_dir / "turn"),
            "stdout_path": str(self.tmp_dir / "stdout.log"),
            "stderr_path": str(self.tmp_dir / "stderr.log"),
            "last_message_path": str(self.tmp_dir / "last-message.txt"),
            "result_path": str(self.tmp_dir / "result.json"),
            "started_at": started_at,
            "last_activity_at": started_at,
            "heartbeat_count": 0,
            "stdout_chars": 0,
            "stderr_chars": 0,
        }
        persistence = run_persistence._RunPersistence(
            write_state=False, append_events=False
        )
        live_turn = run_commit._LiveTurn(
            payload=payload,
            event_path=event_path,
            progress=run_reporting._ProgressReporter(enabled=False),
            active_turn=active_turn,
            persistence=persistence,
            heartbeat_interval=3600,
        )
        write_state = mock.Mock(wraps=persistence.write_state)

        with mock.patch.object(persistence, "write_state", write_state):
            live_turn.start()
            result = _PythonScriptCopilotAdapter(fake_harness).run(
                cwd=self.tmp_dir,
                plan_dir=self.tmp_dir,
                prompt="noop",
                stream_callback=live_turn.record_activity,
            )
            active_snapshot = dict(payload["active_turn"])
            live_turn.finish(clock.utc_now())

        expected_stdout = "".join(f"out-{index:05d}\n" for index in range(line_count))
        expected_stderr = "".join(f"err-{index:05d}\n" for index in range(line_count))
        self.assertEqual(expected_stdout, result.stdout)
        self.assertEqual(expected_stderr, result.stderr)
        self.assertEqual(2, write_state.call_count)
        self.assertEqual(len(expected_stdout), active_snapshot["stdout_chars"])
        self.assertEqual(len(expected_stderr), active_snapshot["stderr_chars"])
        self.assertIn(active_snapshot["last_activity_stream"], {"stdout", "stderr"})
        assert result.stream_io is not None
        self.assertEqual(line_count, result.stream_io["stdout_chunks"])
        self.assertEqual(line_count, result.stream_io["stderr_chunks"])
        self.assertEqual(len(expected_stdout), result.stream_io["stdout_chars"])
        self.assertEqual(len(expected_stderr), result.stream_io["stderr_chars"])
        self.assertGreater(result.stream_io["callback_seconds"], 0.0)

    def test_callback_seconds_accumulates_across_both_reader_threads(self) -> None:
        fake_harness = self._write_executable(
            "fake-copilot-callback-timing",
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import sys, threading",
                    "def emit(stream, prefix):",
                    "    stream.write(f'{prefix}-1\\n{prefix}-2\\n')",
                    "    stream.flush()",
                    "threads = [",
                    "    threading.Thread(target=emit, args=(sys.stdout, 'out')) ,",
                    "    threading.Thread(target=emit, args=(sys.stderr, 'err')) ,",
                    "]",
                    "for thread in threads:",
                    "    thread.start()",
                    "for thread in threads:",
                    "    thread.join()",
                    "",
                ]
            ),
        )

        def slow_callback(stream_name: harnesses.StreamName, text: str) -> None:
            del stream_name, text
            time.sleep(0.003)

        result = _PythonScriptCopilotAdapter(fake_harness).run(
            cwd=self.tmp_dir,
            plan_dir=self.tmp_dir,
            prompt="noop",
            stream_callback=slow_callback,
        )

        assert result.stream_io is not None
        self.assertEqual(2, result.stream_io["stdout_chunks"])
        self.assertEqual(2, result.stream_io["stderr_chunks"])
        self.assertGreaterEqual(result.stream_io["callback_seconds"], 0.01)

    def test_a_failing_stream_callback_keeps_the_completed_turn(self) -> None:
        # One ENOSPC appending to the provisional stdout.log must not discard
        # a turn that already exited 0 with its whole output captured.
        fake_harness = self._write_executable(
            "fake-copilot-callback-failure",
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "print('turn done', flush=True)",
                    "",
                ]
            ),
        )

        def failing_callback(stream_name: harnesses.StreamName, text: str) -> None:
            del stream_name, text
            raise OSError(28, "No space left on device")

        with mock.patch("sys.stderr") as stderr:
            result = _PythonScriptCopilotAdapter(fake_harness).run(
                cwd=self.tmp_dir,
                plan_dir=self.tmp_dir,
                prompt="noop",
                stream_callback=failing_callback,
            )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("turn done", result.stdout)
        self.assertEqual(
            ("OSError: [Errno 28] No space left on device",), result.stream_errors
        )
        self.assertIn("stream reading degraded", str(stderr.write.call_args_list))

    def test_reader_join_bounded_despite_pipe_holding_grandchild(self) -> None:
        root = self.tmp_dir / "trees"
        _parent_script, grandchild_script = write_process_tree_scripts(root)
        self.addCleanup(kill_marked_pids, root / "grandchildren")
        fake_harness = self._write_executable(
            "fake-copilot",
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import pathlib, subprocess, sys, time",
                    f"root = pathlib.Path({str(root)!r})",
                    "subprocess.Popen(",
                    "    [",
                    "        sys.executable,",
                    f"        {str(grandchild_script)!r},",
                    "        'harness',",
                    "        str(root),",
                    "    ],",
                    "    start_new_session=True,",
                    ")",
                    "while not (root / 'grandchildren' / 'harness').exists():",
                    "    time.sleep(0.01)",
                    "print('harness done', flush=True)",
                    "",
                ]
            ),
        )
        fired: list[int] = []

        start = time.monotonic()
        result = _PythonScriptCopilotAdapter(fake_harness).run(
            cwd=self.tmp_dir,
            plan_dir=self.tmp_dir,
            prompt="noop",
            on_final_result=lambda: fired.append(1),
        )
        elapsed = time.monotonic() - start

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("harness done", result.stdout)
        # The detached grandchild inherited the output pipes and is still
        # alive, so the reader threads never saw EOF: control returned through
        # the bounded join instead of waiting out the grandchild's 60s sleep.
        self.assertLess(elapsed, 30.0)
        assert_marked_pids_alive(root / "grandchildren", label="detached grandchild")
        # The passthrough processor never reports a final result, so the hook
        # stays silent for harnesses without structured output.
        self.assertEqual([], fired)
