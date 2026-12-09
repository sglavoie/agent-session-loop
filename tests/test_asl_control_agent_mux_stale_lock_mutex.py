"""Stale lock mutex and sidecar ordering tests."""

from __future__ import annotations

import ast
import fcntl
import inspect
import io
import os
import socket
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    state,
    state_locks,
)

from .asl_stale_lock_support import StaleLockBase


class StaleLockMutexTests(StaleLockBase):
    """Lock mutations serialize on the mutex and never delete a replacement."""

    def test_lock_mutations_queue_behind_a_sidecar_that_outlives_the_lock(
        self,
    ) -> None:
        mutex_path = self.lock_path.parent / state_locks.LOCK_MUTEX_FILE_NAME
        taken = threading.Event()
        held_results: list[bool] = []

        def hold_the_mutex() -> None:
            with state_locks._plan_lock_mutex(self.lock_path) as held:
                held_results.append(held)
                taken.set()
                time.sleep(self.MUTEX_HOLD_SECONDS)

        def elapsed_while_blocked(call):
            taken.clear()
            holder = threading.Thread(target=hold_the_mutex)
            holder.start()
            self.assertTrue(taken.wait(10.0))
            started = time.monotonic()
            result = call()
            waited = time.monotonic() - started
            holder.join(10.0)
            return result, waited

        lock_info, acquire_waited = elapsed_while_blocked(
            lambda: state_locks.acquire_lock(self.plan_dir, self.state_dir)
        )
        self.assertEqual(os.getpid(), lock_info.pid)
        self.assertGreaterEqual(acquire_waited, self.MUTEX_HOLD_SECONDS / 2)

        unlocked, unlock_waited = elapsed_while_blocked(
            lambda: state_locks.unlock_plan(self.plan_dir, self.state_dir, force=True)
        )
        self.assertTrue(unlocked.removed)
        self.assertGreaterEqual(unlock_waited, self.MUTEX_HOLD_SECONDS / 2)

        self.assertEqual([True, True], held_results)
        # The ownership record comes and goes; the thing that orders its
        # replacement has to be a different, stable file.
        self.assertFalse(self.lock_path.exists())
        self.assertTrue(mutex_path.exists())
        self.assertNotEqual(self.lock_path, mutex_path)

    def test_release_leaves_a_replacement_lock_when_the_mutex_is_contended(
        self,
    ) -> None:
        # The run that owned the lock was taken over: a live runner published
        # its own record while this one was ending. A release that unlinks on a
        # timed-out claim deletes that record and puts two runners on one plan.
        self.write_lock(pid=os.getpid(), hostname=socket.gethostname())
        replacement = self.lock_path.read_bytes()
        holding = threading.Event()
        release_returned = threading.Event()
        held_results: list[bool] = []

        def hold_the_mutex() -> None:
            with state_locks._plan_lock_mutex(self.lock_path) as held:
                held_results.append(held)
                holding.set()
                # Held until the release under test has returned, so the claim
                # outlives the bound by construction rather than by timing.
                release_returned.wait(30.0)

        holder = threading.Thread(target=hold_the_mutex)
        holder.start()
        buffer = io.StringIO()
        try:
            self.assertTrue(holding.wait(10.0))
            started = time.monotonic()
            with (
                mock.patch.object(
                    state_locks, "LOCK_MUTEX_WAIT_SECONDS", self.CONTENDED_BOUND_SECONDS
                ),
                redirect_stderr(buffer),
            ):
                state_locks.release_lock(self.plan_dir, self.state_dir)
            waited = time.monotonic() - started
        finally:
            release_returned.set()
            holder.join(10.0)

        self.assertEqual([True], held_results)
        self.assertGreaterEqual(waited, self.CONTENDED_BOUND_SECONDS)
        self.assertEqual(replacement, self.lock_path.read_bytes())
        self.assertIn("left the lock", buffer.getvalue())
        self.assertIn(str(self.lock_path), buffer.getvalue())
        # The surviving owner is live, so the plan stays single-runner.
        with self.assertRaises(state.StateError) as raised:
            state_locks.acquire_lock(self.plan_dir, self.state_dir)
        self.assertIn("plan is locked by pid", str(raised.exception))
        # Fail-closed, not fail-always: an uncontended release still removes it.
        state_locks.release_lock(self.plan_dir, self.state_dir)
        self.assertFalse(self.lock_path.exists())

    def test_release_leaves_a_lock_that_names_another_process(self) -> None:
        # `asl unlock --force` and a fresh `asl run` leave the new runner's lock
        # at this path; the forced-out process's teardown must not delete it.
        state_locks.acquire_lock(self.plan_dir, self.state_dir)
        state_locks.unlock_plan(self.plan_dir, self.state_dir, force=True)
        successor = os.getppid()
        self.write_lock(pid=successor, hostname=socket.gethostname())
        replacement = self.lock_path.read_bytes()

        buffer = io.StringIO()
        with redirect_stderr(buffer):
            state_locks.release_lock(self.plan_dir, self.state_dir)

        self.assertEqual(replacement, self.lock_path.read_bytes())
        self.assertIn(f"belongs to pid {successor}", buffer.getvalue())

        # A lock this process does own is still removed.
        self.lock_path.unlink()
        state_locks.acquire_lock(self.plan_dir, self.state_dir)
        state_locks.release_lock(self.plan_dir, self.state_dir)
        self.assertFalse(self.lock_path.exists())

    def test_a_lock_that_is_not_utf8_reads_as_invalid(self) -> None:
        self.lock_path.write_bytes(b"\xff\xfe{")

        lock_info = state_locks.inspect_lock_info(self.plan_dir, self.state_dir)

        self.assertIsNotNone(lock_info)
        assert lock_info is not None
        self.assertTrue(lock_info.stale)
        self.assertTrue(lock_info.reason.startswith("invalid lock file:"))

    def test_an_unopenable_mutex_is_reported_as_such_not_as_contention(
        self,
    ) -> None:
        real_open = os.open
        mutex_path = self.lock_path.parent / state_locks.LOCK_MUTEX_FILE_NAME

        def refuse_the_mutex(path, *args, **kwargs):
            if Path(path) == mutex_path:
                raise PermissionError(13, "Permission denied", str(path))
            return real_open(path, *args, **kwargs)

        self.write_lock(pid=self.DEAD_PID, hostname=socket.gethostname())
        with mock.patch.object(state_locks.os, "open", side_effect=refuse_the_mutex):
            started = time.monotonic()
            with self.assertRaises(state.StateError) as acquired:
                state_locks.acquire_lock(self.plan_dir, self.state_dir)
            with self.assertRaises(state.StateError) as unlocked:
                state_locks.unlock_plan(self.plan_dir, self.state_dir, force=True)
            buffer = io.StringIO()
            with redirect_stderr(buffer):
                state_locks.release_lock(self.plan_dir, self.state_dir)
            waited = time.monotonic() - started

        for message in (
            str(acquired.exception),
            str(unlocked.exception),
            buffer.getvalue(),
        ):
            with self.subTest(message=message):
                self.assertIn("could not open the lock mutex", message)
                self.assertIn("Permission denied", message)
                self.assertNotIn("another process is mutating", message)
        # Not contention, so nothing waited out the mutex bound.
        self.assertLess(waited, state_locks.LOCK_MUTEX_WAIT_SECONDS)
        self.assertTrue(self.lock_path.exists())

    def test_an_interrupt_while_waiting_for_the_mutex_closes_its_descriptor(
        self,
    ) -> None:
        mutex_path = self.lock_path.parent / state_locks.LOCK_MUTEX_FILE_NAME
        holder = os.open(mutex_path, os.O_RDWR | os.O_CREAT, 0o644)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        real_open = os.open
        opened: list[int] = []

        def record_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if Path(path) == mutex_path:
                opened.append(fd)
            return fd

        with (
            mock.patch.object(state_locks.os, "open", side_effect=record_open),
            mock.patch.object(state_locks.time, "sleep", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
            state_locks._plan_lock_mutex(self.lock_path, wait_seconds=5.0),
        ):
            self.fail("the contended mutex must not be entered")

        # The poll sleep is where a contended claim spends its time, so it is
        # where an interrupt lands; the descriptor must not outlive it.
        self.assertEqual(1, len(opened))
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_every_lock_mutation_path_branches_on_the_mutex_claim(self) -> None:
        tree = ast.parse(inspect.getsource(state_locks))
        mutators = {
            node.name: node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and any(
                isinstance(child, ast.Name) and child.id == "_plan_lock_mutex"
                for child in ast.walk(node)
            )
        }
        self.assertEqual(
            {
                "_reclaim_dead_local_lock",
                "acquire_lock",
                "release_lock",
                "unlock_plan",
            },
            set(mutators) - {"_plan_lock_mutex"},
        )

        for name, node in mutators.items():
            if name == "_plan_lock_mutex":
                continue
            with self.subTest(mutator=name):
                claims = [
                    item
                    for statement in ast.walk(node)
                    if isinstance(statement, ast.With)
                    for item in statement.items
                    if isinstance(item.context_expr, ast.Call)
                    and isinstance(item.context_expr.func, ast.Name)
                    and item.context_expr.func.id == "_plan_lock_mutex"
                ]
                self.assertEqual(1, len(claims))
                bound = claims[0].optional_vars
                # Referencing the contextmanager proves nothing: the repaired
                # defect was a mutator that entered it and then mutated
                # regardless of what it yielded. The claim has to be read.
                self.assertIsInstance(bound, ast.Name)
                assert isinstance(bound, ast.Name)
                self.assertTrue(
                    any(
                        isinstance(child, ast.Name)
                        and child.id == bound.id
                        and isinstance(child.ctx, ast.Load)
                        for child in ast.walk(node)
                    ),
                    f"{name} binds the mutex claim without ever reading it",
                )


if __name__ == "__main__":
    unittest.main()
