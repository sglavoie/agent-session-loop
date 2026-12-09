"""AgentMuxSuiteIsolationTests, StaleLockReclamationTests.

Split from tests/test_asl_control.py."""

from __future__ import annotations

import io
import os
import socket
import threading
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    agent_mux_delivery,
    run_agent_mux_notify,
    state,
    state_locks,
)

from .asl_stale_lock_support import StaleLockBase


class AgentMuxSuiteIsolationTests(unittest.TestCase):
    """Lock in the suite-wide default: no live AgentMux delivery."""

    def test_suite_environment_forces_notification_off(self) -> None:
        # tests/support.py exports the kill switch at import time; every
        # nested ASL subprocess inherits it, so the full suite produces zero
        # live lifecycle events even with a real amx on PATH.
        self.assertEqual(
            agent_mux_delivery.NOTIFY_OFF,
            os.environ.get(agent_mux_delivery.NOTIFY_ENV_VAR),
        )
        self.assertFalse(run_agent_mux_notify._agent_mux_notify_enabled())

    def test_notify_helpers_short_circuit_under_suite_default(self) -> None:
        with (
            mock.patch.object(agent_mux_delivery.shutil, "which") as which,
            mock.patch.object(agent_mux_delivery.subprocess, "run") as run,
        ):
            run_agent_mux_notify._notify_agent_mux_loop_started({"run_id": "run-x"})
            run_agent_mux_notify._notify_agent_mux_loop_finished({"run_id": "run-x"})

        which.assert_not_called()
        run.assert_not_called()


class StaleLockReclamationTests(StaleLockBase):
    """Reading a lock clears it only when this host can prove its owner died."""

    def test_dead_pid_on_this_host_is_reclaimed_and_logged(self) -> None:
        self.write_lock(pid=self.DEAD_PID, hostname=socket.gethostname())

        lock_info, stderr = self.read_lock_info()

        # The caller still learns what was found; only the file is gone.
        self.assertTrue(lock_info.stale)
        self.assertEqual(f"pid {self.DEAD_PID} is not running", lock_info.reason)
        self.assertFalse(self.lock_path.exists())
        self.assertIn("reclaimed stale lock", stderr)
        self.assertIn(str(self.lock_path), stderr)

    def test_a_reused_pid_on_this_host_is_reclaimed(self) -> None:
        # The owner died without cleanup and an unrelated process now holds
        # its pid: a live pid alone would keep the plan locked forever.
        self.write_lock(
            pid=os.getpid(),
            hostname=socket.gethostname(),
            process_start="Thu Jan  1 00:00:00 1970",
        )

        with mock.patch.object(
            state_locks.process_tree,
            "process_birth",
            return_value="Sun Oct 25 10:00:00 2026",
        ):
            lock_info, stderr = self.read_lock_info()

        self.assertTrue(lock_info.stale)
        self.assertIn(f"pid {os.getpid()} was reused", lock_info.reason)
        self.assertFalse(self.lock_path.exists())
        self.assertIn("reclaimed stale lock", stderr)

    def test_a_live_owner_with_a_matching_or_unknown_birth_stays_active(
        self,
    ) -> None:
        for current in ("Sun Oct 25 10:00:00 2026", None):
            with self.subTest(current=current):
                self.write_lock(
                    pid=os.getpid(),
                    hostname=socket.gethostname(),
                    process_start="Sun Oct 25 10:00:00 2026",
                )
                with mock.patch.object(
                    state_locks.process_tree, "process_birth", return_value=current
                ):
                    lock_info, stderr = self.read_lock_info()

                self.assertFalse(lock_info.stale)
                self.assertTrue(self.lock_path.exists())
                self.assertEqual("", stderr)

    def test_dead_pid_from_another_host_is_refused(self) -> None:
        self.write_lock(pid=self.DEAD_PID, hostname="some-other-host")
        before = self.lock_path.read_bytes()

        lock_info, stderr = self.read_lock_info()

        # A remote pid is unknowable here, so `asl unlock` stays the only path.
        self.assertEqual("lock was recorded on host some-other-host", lock_info.reason)
        self.assertEqual(before, self.lock_path.read_bytes())
        self.assertEqual("", stderr)

    def test_legacy_lock_without_hostname_is_refused(self) -> None:
        # Predates the hostname field, so the pid names no process table.
        self.write_lock(pid=self.DEAD_PID, hostname=None)
        before = self.lock_path.read_bytes()

        lock_info, stderr = self.read_lock_info()

        self.assertEqual(f"pid {self.DEAD_PID} is not running", lock_info.reason)
        self.assertEqual(before, self.lock_path.read_bytes())
        self.assertEqual("", stderr)

    def test_live_pid_is_never_reclaimed(self) -> None:
        self.write_lock(pid=os.getpid(), hostname=socket.gethostname())
        before = self.lock_path.read_bytes()

        lock_info, stderr = self.read_lock_info()

        self.assertTrue(lock_info.active)
        self.assertEqual(before, self.lock_path.read_bytes())
        self.assertEqual("", stderr)

    def test_lock_taken_over_between_the_proof_and_the_unlink_survives(self) -> None:
        self.write_lock(pid=self.DEAD_PID, hostname=socket.gethostname())
        real_is_pid_running = state.is_pid_running

        def takeover(pid: int) -> bool:
            # The window a bare unlink would lose: a new runner reclaims the
            # dead lock while this reader is still proving the old owner gone.
            self.write_lock(pid=os.getpid(), hostname=socket.gethostname())
            return real_is_pid_running(pid)

        with mock.patch.object(state, "is_pid_running", takeover):
            lock_info, stderr = self.read_lock_info()

        self.assertTrue(lock_info.stale)
        self.assertTrue(self.lock_path.exists())
        self.assertEqual("", stderr)
        # Re-reading judges the lock that is actually there now.
        self.assertTrue(self.read_lock_info()[0].active)

    def test_delayed_reclaim_cannot_delete_a_replacement_live_lock(self) -> None:
        # One reclaimer is stalled between validating the dead payload and
        # unlinking it while a second reclaims the same lock and a runner
        # publishes its own over the freed path. Unserialized, the stalled
        # unlink lands on that replacement and two runners drive one plan.
        self.write_lock(pid=self.DEAD_PID, hostname=socket.gethostname())
        real_read_json = state_locks._read_json_object_safe
        window_open = threading.Event()
        competitor_done = threading.Event()
        failures: list[BaseException] = []
        stalled_threads: list[threading.Thread] = []

        def stall_after_the_equality_read(path: Path) -> dict[str, object] | None:
            raw = real_read_json(path)
            if path == self.lock_path and threading.current_thread() in stalled_threads:
                window_open.set()
                # Under a correct mutex the competitor cannot publish inside
                # this window, so the event never arrives and the wait always
                # runs to its bound.
                competitor_done.wait(self.RECLAIM_WINDOW_SECONDS)
            return raw

        def stalled_reclaimer() -> None:
            try:
                state_locks.read_lock_info(self.plan_dir, self.state_dir)
            except BaseException as error:  # pragma: no cover - reported below
                failures.append(error)

        def competitor() -> None:
            try:
                state_locks.read_lock_info(self.plan_dir, self.state_dir)
                state_locks.acquire_lock(self.plan_dir, self.state_dir)
            except BaseException as error:  # pragma: no cover - reported below
                failures.append(error)
            finally:
                competitor_done.set()

        reclaimer = threading.Thread(target=stalled_reclaimer)
        stalled_threads.append(reclaimer)
        rival = threading.Thread(target=competitor)
        buffer = io.StringIO()
        with (
            mock.patch.object(
                state_locks, "_read_json_object_safe", stall_after_the_equality_read
            ),
            redirect_stderr(buffer),
        ):
            reclaimer.start()
            self.assertTrue(window_open.wait(10.0))
            rival.start()
            reclaimer.join(30.0)
            rival.join(30.0)

        self.assertEqual([], failures)
        self.assertFalse(reclaimer.is_alive())
        self.assertFalse(rival.is_alive())

        surviving = state_locks.read_lock_info(self.plan_dir, self.state_dir)
        self.assertIsNotNone(surviving)
        assert surviving is not None
        self.assertTrue(surviving.active)
        self.assertEqual(os.getpid(), surviving.pid)
        with self.assertRaises(state.StateError) as raised:
            state_locks.acquire_lock(self.plan_dir, self.state_dir)
        self.assertIn("plan is locked by pid", str(raised.exception))
        # The dead lock is removed exactly once, by whichever reclaimer held
        # the mutex; the other finds nothing left to prove stale.
        self.assertEqual(1, buffer.getvalue().count("reclaimed stale lock"))


if __name__ == "__main__":
    unittest.main()
