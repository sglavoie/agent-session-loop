"""Parallel verification tests."""

from __future__ import annotations

import json
import threading

from agent_session_loop import (
    contracts,
    verification_models,
    verification_run,
    verification_transitions,
)
from tests.asl_verification_parallel_support import ParallelVerificationBase


class ParallelVerificationTests(ParallelVerificationBase):
    """Opt-in `parallel` recipes stay observationally identical to sequential ones."""

    #: Rendezvous on every peer having started, then finish after a per-check
    #: delay and append the check name to a shared completion log. A sequential
    #: executor can never clear the rendezvous, so it exits 1 on the deadline.
    RENDEZVOUS_SOURCE = (
        "import os, sys, time\n"
        "name, delay, root, total = sys.argv[1:5]\n"
        "started = os.path.join(root, 'started')\n"
        "os.makedirs(started, exist_ok=True)\n"
        "open(os.path.join(started, name), 'w').close()\n"
        "deadline = time.monotonic() + 10\n"
        "while len(os.listdir(started)) < int(total):\n"
        "    if time.monotonic() > deadline:\n"
        "        sys.exit(1)\n"
        "    time.sleep(0.01)\n"
        "time.sleep(float(delay))\n"
        "with open(os.path.join(root, 'order.txt'), 'a') as handle:\n"
        "    handle.write(name + '\\n')\n"
    )

    def _recording_observer(
        self,
    ) -> tuple[verification_models.VerificationObserver, list[tuple[str, str, str]]]:
        seen: list[tuple[str, str, str]] = []
        lock = threading.Lock()

        def started(event: verification_models.CheckStartedEvent) -> None:
            with lock:
                seen.append(("started", event.name, event.kind))

        def finished(event: verification_models.CheckFinishedEvent) -> None:
            with lock:
                seen.append(("finished", event.name, event.kind))

        observer = verification_models.VerificationObserver(
            on_check_started=started, on_check_finished=finished
        )
        return observer, seen

    def _rendezvous_checks(
        self, delays: tuple[float, ...]
    ) -> tuple[contracts.CommandCheck, ...]:
        script = self.repo_root / "rendezvous.py"
        script.write_text(self.RENDEZVOUS_SOURCE, encoding="utf-8")
        return tuple(
            contracts.CommandCheck(
                name=f"cmd-{index}",
                argv=(
                    "python3",
                    str(script),
                    f"cmd-{index}",
                    str(delay),
                    str(self.repo_root),
                    str(len(delays)),
                ),
                timeout_seconds=30.0,
            )
            for index, delay in enumerate(delays)
        )

    def test_command_checks_run_concurrently_and_report_in_declared_order(
        self,
    ) -> None:
        # Longest delay first, so real completion order is the reverse of the
        # declared order and any completion-ordered assembly would show it.
        checks = self._rendezvous_checks((0.4, 0.2, 0.0))
        observer, seen = self._recording_observer()

        result = verification_run.run_verification(
            self._contract(checks, parallel=True),
            repo_root=self.repo_root,
            observer=observer,
        )

        self.assertTrue(result.passed, [check.detail for check in result.checks])
        self.assertEqual(
            ["cmd-0", "cmd-1", "cmd-2"], [check.name for check in result.checks]
        )
        completion_order = (
            (self.repo_root / "order.txt").read_text(encoding="utf-8").split()
        )
        self.assertEqual(["cmd-2", "cmd-1", "cmd-0"], completion_order)
        self.assertEqual(
            {("started", f"cmd-{i}", "command") for i in range(3)}
            | {("finished", f"cmd-{i}", "command") for i in range(3)},
            set(seen),
        )

    def test_file_and_regex_checks_complete_before_commands_start(self) -> None:
        (self.repo_root / "README.md").write_text("hello\n", encoding="utf-8")
        checks = (
            self._rendezvous_checks((0.0, 0.0))[0],
            contracts.FileExistsCheck(name="readme", path="README.md"),
            self._rendezvous_checks((0.0, 0.0))[1],
            contracts.RegexInFileCheck(
                name="greeting", path="README.md", pattern="hello"
            ),
        )
        observer, seen = self._recording_observer()

        result = verification_run.run_verification(
            self._contract(checks, parallel=True),
            repo_root=self.repo_root,
            observer=observer,
        )

        self.assertTrue(result.passed, [check.detail for check in result.checks])
        self.assertEqual(
            ["cmd-0", "readme", "cmd-1", "greeting"],
            [check.name for check in result.checks],
        )
        # The non-command prefix is fully drained, in declared order, before
        # the first command check is dispatched.
        self.assertEqual(
            [
                ("started", "readme", "file_exists"),
                ("finished", "readme", "file_exists"),
                ("started", "greeting", "regex_in_file"),
                ("finished", "greeting", "regex_in_file"),
            ],
            seen[:4],
        )

    def test_single_command_check_recipe_stays_sequential(self) -> None:
        (self.repo_root / "README.md").write_text("hello\n", encoding="utf-8")
        checks = (
            contracts.CommandCheck(
                name="only-command",
                argv=("python3", "-c", "pass"),
                timeout_seconds=30.0,
            ),
            contracts.FileExistsCheck(name="readme", path="README.md"),
        )
        observer, seen = self._recording_observer()

        result = verification_run.run_verification(
            self._contract(checks, parallel=True),
            repo_root=self.repo_root,
            observer=observer,
        )

        self.assertTrue(result.passed)
        self.assertEqual(
            ["only-command", "readme"], [check.name for check in result.checks]
        )
        self.assertEqual(
            [
                ("started", "only-command", "command"),
                ("finished", "only-command", "command"),
                ("started", "readme", "file_exists"),
                ("finished", "readme", "file_exists"),
            ],
            seen,
        )

    def test_per_check_timeouts_are_enforced_under_parallel_dispatch(self) -> None:
        checks = (
            contracts.CommandCheck(
                name="sleeper",
                argv=("python3", "-c", "import time; time.sleep(30)"),
                timeout_seconds=0.2,
            ),
            contracts.CommandCheck(
                name="quick",
                argv=("python3", "-c", "pass"),
                timeout_seconds=30.0,
            ),
        )

        result = verification_run.run_verification(
            self._contract(checks, parallel=True), repo_root=self.repo_root
        )

        self.assertFalse(result.passed)
        self.assertEqual(["sleeper", "quick"], [check.name for check in result.checks])
        self.assertEqual("command-timeout", result.checks[0].failure_reason)
        self.assertEqual("pass", result.checks[1].status)

    def _failing_checks(self) -> tuple[contracts.CommandCheck, ...]:
        return tuple(
            contracts.CommandCheck(
                name=name,
                argv=(
                    "python3",
                    "-c",
                    f"import sys; sys.stdout.write({name!r}); sys.exit({code})",
                ),
                timeout_seconds=30.0,
            )
            for name, code in (("alpha", 3), ("beta", 4), ("gamma", 5))
        )

    def test_parallel_failures_match_sequential_details_and_fingerprint(self) -> None:
        checks = self._failing_checks()

        sequential = verification_run.run_verification(
            self._contract(checks, parallel=False), repo_root=self.repo_root
        )
        parallel = verification_run.run_verification(
            self._contract(checks, parallel=True), repo_root=self.repo_root
        )

        def details(
            result: verification_models.VerificationResult, parallel_flag: bool
        ) -> dict:
            payload = verification_transitions.verification_failure_details(
                result, self._contract(checks, parallel=parallel_flag)
            )
            for row in [*payload["checks"], *payload["failures"]]:
                row.pop("duration_seconds")
                # Per-execution evidence like timings: the sweep report names
                # the PIDs of *this* run, so it can never match across two.
                self.assertIsNotNone(row.pop("sweep"))
            return payload

        sequential_details = details(sequential, False)
        parallel_details = details(parallel, True)
        self.assertEqual(
            json.dumps(sequential_details, sort_keys=True),
            json.dumps(parallel_details, sort_keys=True),
        )
        self.assertEqual(
            verification_transitions.verification_fingerprint(sequential_details),
            verification_transitions.verification_fingerprint(parallel_details),
        )
        self.assertIsNotNone(
            verification_transitions.verification_fingerprint(parallel_details)
        )
