"""Admission-order and portability tests for `agent_session_loop.run_entry`.

The ordered gate a run passes before a loop exists: a refusal before the lock
never reaches the locked run, contention is checked only under our own published
claim, and the lock is released whatever the locked run does. The extraction,
delegation and seam contracts live in `tests/test_asl_run_entry.py`.
"""

from __future__ import annotations

import inspect
import io
import json
import os
import signal
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import Any
from unittest import mock

from agent_session_loop import run_entry, run_errors, state_locks
from agent_session_loop.run_errors import RunError
from tests.support_asl_run_entry import EntryFixture
from tests.support_base import parse_cli_args as _parse

ASL_TEST_PORTABLE = True


class AdmissionOrderTests(unittest.TestCase):
    """The ordered gate a run passes before a loop exists."""

    def test_a_malformed_plan_never_reaches_the_locked_run(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        (fixture.plan_dir / "session-1.md").unlink()
        code, payload = fixture.run()
        self.assertEqual(1, code)
        self.assertEqual("malformed-plan", payload["pause_reason"])
        self.assertEqual([], fixture.calls)

    def test_an_input_error_never_reaches_the_locked_run(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        code, payload = fixture.run("--cwd", str(fixture.root / "nope"))
        self.assertEqual(1, code)
        self.assertEqual("input-error", payload["reason"])
        self.assertEqual([], fixture.calls)

    def test_contention_is_checked_only_after_the_lock_is_acquired(self) -> None:
        source = inspect.getsource(run_entry.run_from_args)
        acquired = source.index("state_locks.acquire_lock(")
        contended = source.index("run_contention.detect_conflicts(")
        # A check before the acquire leaves two racing starters blind to each
        # other and both proceed; checking under our own published claim means
        # the worst case is both refusing.
        self.assertLess(acquired, contended)

    def test_the_lock_is_released_when_the_locked_run_raises(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        code, payload = fixture.run(raises=RunError("boom"))
        self.assertEqual(1, code)
        self.assertEqual("run-error", payload["reason"])
        self.assertEqual(1, len(fixture.calls))
        # The lock is gone, so a second run can take it.
        second = EntryFixture(self, ("pending",))
        second.plan_dir = fixture.plan_dir
        second.state_dir = fixture.state_dir
        second.plan_state = fixture.plan_state
        code, _payload = second.run()
        self.assertEqual(0, code)
        self.assertEqual(1, len(second.calls))

    def test_an_interrupt_pauses_with_the_interrupted_exit_code(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        tokens = fixture.tokens()
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = run_entry.run_from_args(
                _parse(tokens),
                run_argv=tokens[1:],
                run_locked=fixture.locked(raises=KeyboardInterrupt()),
            )
        payload = json.loads(out.getvalue())
        self.assertEqual(run_entry.turn_execution_constants.INTERRUPTED_EXIT, code)
        self.assertEqual("interrupted", payload["pause_reason"])

    def test_a_termination_signal_takes_the_interrupt_path(self) -> None:
        # Left at their defaults, SIGTERM and SIGHUP ended the process with no
        # terminal record, no restored TTY and the harness's group still alive.
        for signum in run_errors.TERMINATION_SIGNALS:
            with self.subTest(signal=signal.Signals(signum).name):
                before = signal.getsignal(signum)
                fixture = EntryFixture(self, ("pending",))
                seen: list[object] = []

                def _signalled(
                    *, _signum: int = signum, _seen: list[object] = seen, **kwargs: Any
                ) -> tuple[int, dict[str, Any]]:
                    _seen.append(signal.getsignal(_signum))
                    os.kill(os.getpid(), _signum)
                    raise AssertionError("the signal did not interrupt the run")

                tokens = fixture.tokens()
                out = io.StringIO()
                with redirect_stdout(out), redirect_stderr(io.StringIO()):
                    code = run_entry.run_from_args(
                        _parse(tokens), run_argv=tokens[1:], run_locked=_signalled
                    )

                payload = json.loads(out.getvalue())
                self.assertEqual(
                    run_entry.turn_execution_constants.INTERRUPTED_EXIT, code
                )
                self.assertEqual("interrupted", payload["pause_reason"])
                self.assertEqual(
                    f"run interrupted by {signal.Signals(signum).name}",
                    payload["pause_message"],
                )
                self.assertNotEqual(before, seen[0])
                self.assertEqual(before, signal.getsignal(signum))
                # The lock was released on the way out.
                self.assertIsNone(
                    state_locks.read_lock_info(fixture.plan_dir, fixture.state_dir)
                )

    def test_an_ignored_hangup_stays_ignored(self) -> None:
        # `nohup asl run` asked to survive a closed terminal.
        previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGHUP, previous)
        fixture = EntryFixture(self, ("pending",))

        def _hung_up(**kwargs: Any) -> tuple[int, dict[str, Any]]:
            os.kill(os.getpid(), signal.SIGHUP)
            return 0, {"plan_dir": str(fixture.plan_dir), "ok": True}

        tokens = fixture.tokens()
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = run_entry.run_from_args(
                _parse(tokens), run_argv=tokens[1:], run_locked=_hung_up
            )

        self.assertEqual(0, code)
        self.assertIs(signal.SIG_IGN, signal.getsignal(signal.SIGHUP))

    def test_the_locked_runs_payload_is_the_one_that_is_emitted(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        code, payload = fixture.run(result=(3, {"ok": False, "marker": "from-loop"}))
        self.assertEqual(3, code)
        self.assertEqual("from-loop", payload["marker"])


class PortabilityTests(unittest.TestCase):
    """Nothing on this path spawns a process, which is what earns PORTABLE."""

    def test_driving_the_entry_point_spawns_no_process(self) -> None:
        fixture = EntryFixture(self, ("pending",))

        def _refuse(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("run_entry spawned an external process")

        with (
            mock.patch.object(subprocess, "Popen", _refuse),
            mock.patch.object(subprocess, "run", _refuse),
            mock.patch.object(subprocess, "call", _refuse),
            mock.patch.object(subprocess, "check_call", _refuse),
            mock.patch.object(subprocess, "check_output", _refuse),
        ):
            code, _payload = fixture.run()
        self.assertEqual(0, code)


if __name__ == "__main__":
    unittest.main()
