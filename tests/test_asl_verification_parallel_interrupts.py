"""Parallel verification: interrupts and process-tree cleanup.

Split from tests/test_asl_verification_parallel.py."""

from __future__ import annotations

import os
import threading
import time
from unittest import mock

from agent_session_loop import (
    contracts,
    verification_checks,
    verification_models,
    verification_run,
)
from tests.asl_verification_parallel_support import ParallelVerificationBase
from tests.support import (
    assert_marked_pids_exited,
    kill_marked_pids,
    write_process_tree_scripts,
)


class ParallelVerificationInterruptTests(ParallelVerificationBase):
    """Interrupts cancel pending checks and reap running process trees."""

    def test_keyboard_interrupt_cancels_pending_checks_and_re_raises(self) -> None:
        total = 6
        marker_dir = self.repo_root / "markers"
        marker_dir.mkdir()
        checks = tuple(
            contracts.CommandCheck(
                name=f"cmd-{index}",
                argv=(
                    "python3",
                    "-c",
                    "import pathlib, sys, time\n"
                    "pathlib.Path(sys.argv[1]).touch()\n"
                    "time.sleep(2)\n",
                    str(marker_dir / f"cmd-{index}"),
                ),
                timeout_seconds=10.0,
            )
            for index in range(total)
        )
        interrupted = threading.Event()

        def started(event: verification_models.CheckStartedEvent) -> None:
            if not interrupted.is_set():
                interrupted.set()
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            verification_run.run_verification(
                self._contract(checks, parallel=True),
                repo_root=self.repo_root,
                observer=verification_models.VerificationObserver(
                    on_check_started=started
                ),
            )

        # At most `max_workers` checks ever started, and the futures still
        # queued behind them were cancelled rather than executed.
        self.assertLess(len(list(marker_dir.iterdir())), total)

    #: Publish this worker's PID under `started/` (via an atomic rename, so the
    #: marker never appears half-written), sleep far longer than the interrupt
    #: window, then record completion under `done/`. A `done` marker or a live
    #: PID after the interrupt means the process outlived the cancellation.
    LONG_SLEEP_SOURCE = (
        "import os, pathlib, sys, time\n"
        "name, root = sys.argv[1], pathlib.Path(sys.argv[2])\n"
        "pending = root / 'pending' / name\n"
        "pending.write_text(str(os.getpid()))\n"
        "os.replace(pending, root / 'started' / name)\n"
        "time.sleep(60)\n"
        "(root / 'done' / name).write_text('completed')\n"
    )

    def test_interrupt_terminates_running_command_processes(self) -> None:
        root = self.repo_root / "interrupt"
        for name in ("pending", "started", "done"):
            (root / name).mkdir(parents=True)
        artifact_dir = self.repo_root / "artifacts"
        workers = 4
        total = workers + 2
        checks = tuple(
            contracts.CommandCheck(
                name=f"cmd-{index}",
                argv=(
                    "python3",
                    "-c",
                    self.LONG_SLEEP_SOURCE,
                    f"cmd-{index}",
                    str(root),
                ),
                timeout_seconds=120.0,
            )
            for index in range(total)
        )
        finished: list[str] = []
        observer = verification_models.VerificationObserver(
            on_check_finished=lambda event: finished.append(event.name)
        )

        def interrupt_once_running(futures: object) -> None:
            # Stands in for a Ctrl-C on the thread driving the dispatch, timed
            # so that every worker is blocked inside a live command process.
            deadline = time.monotonic() + 30
            while len(list((root / "started").iterdir())) < workers:
                if time.monotonic() > deadline:
                    raise AssertionError("command checks never started")
                time.sleep(0.01)
            raise KeyboardInterrupt

        start = time.monotonic()
        with (
            mock.patch.object(verification_run, "as_completed", interrupt_once_running),
            self.assertRaises(KeyboardInterrupt),
        ):
            verification_run.run_verification(
                self._contract(checks, parallel=True),
                repo_root=self.repo_root,
                observer=observer,
                artifact_dir=artifact_dir,
            )
        elapsed = time.monotonic() - start

        started = sorted((root / "started").iterdir())
        # Every worker slot was occupied, and the checks queued behind them
        # were cancelled before they could spawn anything.
        self.assertEqual(workers, len(started))
        # Control returned long before the commands would have exited on their
        # own (60s sleep) or hit their 120s check timeout.
        self.assertLess(elapsed, 30.0)
        for marker in started:
            pid = int(marker.read_text(encoding="utf-8"))
            with self.assertRaises(
                ProcessLookupError, msg=f"{marker.name} survived the interrupt"
            ):
                os.kill(pid, 0)
        # Nothing an abandoned check would have published exists: no completion
        # side effect, no failure artifact, no finished callback.
        self.assertEqual([], sorted((root / "done").iterdir()))
        self.assertFalse(artifact_dir.exists())
        self.assertEqual([], finished)

    def test_interrupt_terminates_whole_command_process_groups(self) -> None:
        root = self.repo_root / "trees"
        parent_script, grandchild_script = write_process_tree_scripts(root)
        artifact_dir = self.repo_root / "artifacts"
        total = 3  # Below the four-worker cap, so every tree is live at once.
        checks = tuple(
            contracts.CommandCheck(
                name=f"cmd-{index}",
                argv=(
                    "python3",
                    str(parent_script),
                    f"cmd-{index}",
                    str(root),
                    str(grandchild_script),
                ),
                timeout_seconds=120.0,
            )
            for index in range(total)
        )
        finished: list[str] = []
        observer = verification_models.VerificationObserver(
            on_check_finished=lambda event: finished.append(event.name)
        )

        def interrupt_once_trees_are_live(_futures: object) -> None:
            # A `started/` marker means that check's grandchild is live too, so
            # the interrupt lands with every process of every tree running.
            deadline = time.monotonic() + 30
            while len(list((root / "started").iterdir())) < total:
                if time.monotonic() > deadline:
                    raise AssertionError("process trees never started")
                time.sleep(0.01)
            raise KeyboardInterrupt

        start = time.monotonic()
        with (
            mock.patch.object(
                verification_run, "as_completed", interrupt_once_trees_are_live
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            verification_run.run_verification(
                self._contract(checks, parallel=True),
                repo_root=self.repo_root,
                observer=observer,
                artifact_dir=artifact_dir,
            )
        elapsed = time.monotonic() - start

        # Control returned without waiting for the 60s sleeps, and without a
        # grandchild's inherited pipe holding the worker joins open.
        self.assertLess(elapsed, 30.0)
        self.assertEqual(total, len(list((root / "started").iterdir())))
        self.assertEqual(total, len(list((root / "grandchildren").iterdir())))
        assert_marked_pids_exited(root / "started", label="command process")
        assert_marked_pids_exited(root / "grandchildren", label="grandchild")
        # Every process that stayed in the group is gone, so the late side
        # effect a survivor writes on being orphaned cannot appear. The
        # detached case is the sibling test below.
        self.assertEqual([], list((root / "late").iterdir()))
        self.assertEqual([], finished)
        self.assertFalse(artifact_dir.exists())

    def test_interrupt_sweeps_detached_descendants(self) -> None:
        """Cancellation reaches `setsid` escapees through the pre-kill snapshot.

        The kill runs on the interrupted thread rather than in the workers, so
        the snapshot has to be taken there too -- once the group kill lands the
        escapee is reparented to pid 1 and its owning worker can no longer walk
        to it. Everything else about cancellation is unchanged: control returns
        bounded, and the abandoned checks publish no result, artifact, or event.
        """
        root = self.repo_root / "trees"
        parent_script, grandchild_script = write_process_tree_scripts(root)
        artifact_dir = self.repo_root / "artifacts"
        self.addCleanup(kill_marked_pids, root / "grandchildren")
        total = 3  # Below the four-worker cap, so every tree is live at once.
        checks = tuple(
            contracts.CommandCheck(
                name=f"cmd-{index}",
                argv=(
                    "python3",
                    str(parent_script),
                    f"cmd-{index}",
                    str(root),
                    str(grandchild_script),
                    "detached",
                ),
                timeout_seconds=120.0,
            )
            for index in range(total)
        )
        finished: list[str] = []
        observer = verification_models.VerificationObserver(
            on_check_finished=lambda event: finished.append(event.name)
        )

        def interrupt_once_trees_are_live(_futures: object) -> None:
            deadline = time.monotonic() + 30
            while len(list((root / "started").iterdir())) < total:
                if time.monotonic() > deadline:
                    raise AssertionError("process trees never started")
                time.sleep(0.01)
            raise KeyboardInterrupt

        start = time.monotonic()
        with (
            mock.patch.object(
                verification_run, "as_completed", interrupt_once_trees_are_live
            ),
            # The escapees hold the pipes, so every killed check's reader join
            # runs to its bound; a short one keeps the probe from paying the
            # production five seconds for a wait it does not assert on.
            mock.patch.object(
                verification_checks, "_ABANDONED_READER_JOIN_SECONDS", 0.5
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            verification_run.run_verification(
                self._contract(checks, parallel=True),
                repo_root=self.repo_root,
                observer=observer,
                artifact_dir=artifact_dir,
            )
        elapsed = time.monotonic() - start

        self.assertEqual(total, len(list((root / "started").iterdir())))
        self.assertEqual(total, len(list((root / "grandchildren").iterdir())))
        assert_marked_pids_exited(root / "started", label="command process")
        # Every escapee outlived the group kill -- the late marker is written
        # only once being orphaned changes its parent PID -- and was then swept.
        self.assertEqual(total, len(list((root / "late").iterdir())))
        assert_marked_pids_exited(root / "grandchildren", label="detached grandchild")
        # An escaped descendant holds the captured pipes open, so cancellation
        # pays the bounded reader join instead of returning immediately -- but
        # it is still bounded, not the escapee's full 60s lifetime.
        self.assertLess(elapsed, 30.0)
        self.assertEqual([], finished)
        self.assertFalse(artifact_dir.exists())
