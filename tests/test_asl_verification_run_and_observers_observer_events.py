"""File and regex checks, gate runs, and observer events of run_verification."""

from __future__ import annotations

import tempfile
from pathlib import Path

from agent_session_loop import (
    contracts,
    plans_files,
    verification_models,
    verification_run,
)
from tests.support_asl_verification import VerificationExecutorFixtures


class RunVerificationObserverEventTests(VerificationExecutorFixtures):
    def test_run_verification_emits_events_in_declared_check_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            (repo_root / "present.txt").write_text("hi\n", encoding="utf-8")
            contract = self._contract(
                checks=(
                    contracts.FileExistsCheck(name="present", path="present.txt"),
                    contracts.CommandCheck(
                        name="middle",
                        argv=("python3", "-c", "import sys; sys.exit(0)"),
                        timeout_seconds=10.0,
                    ),
                    contracts.FileExistsCheck(name="absent", path="nope.txt"),
                )
            )
            observer, events = self._record_observer()

            result = verification_run.run_verification(
                contract, repo_root=repo_root, observer=observer
            )

            self.assertFalse(result.passed)
            self.assertEqual(
                [
                    ("started", 0, "present"),
                    ("finished", 0, "present"),
                    ("started", 1, "middle"),
                    ("finished", 1, "middle"),
                    ("started", 2, "absent"),
                    ("finished", 2, "absent"),
                ],
                [(tag, event.check_index, event.name) for tag, event in events],
            )
            for tag, event in events:
                self.assertEqual(3, event.check_count)
                if tag == "finished":
                    expected_status = "pass" if event.name != "absent" else "fail"
                    self.assertEqual(expected_status, event.result.status)

    def test_run_verification_resolves_observer_cwd_for_command_subdir(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            (repo_root / "nested").mkdir()
            check = contracts.CommandCheck(
                name="pwd",
                argv=("python3", "-c", "import sys; sys.exit(0)"),
                timeout_seconds=10.0,
                cwd="nested",
            )
            contract = self._contract(checks=(check,))
            observer, events = self._record_observer()

            verification_run.run_verification(
                contract, repo_root=repo_root, observer=observer
            )

            started = events[0][1]
            self.assertEqual(
                str(plans_files.canonicalize_path(repo_root / "nested")),
                started.cwd,
            )

    def test_finished_observer_events_name_the_role_each_check_played(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            contract = self._contract(
                checks=(
                    contracts.FileExistsCheck(name="suite", path="missing.txt"),
                    contracts.CommandCheck(
                        name="focused",
                        argv=("python3", "-c", "raise SystemExit(3)"),
                        timeout_seconds=10.0,
                        on_failure_of=("suite",),
                    ),
                )
            )
            observer, events = self._record_observer()

            verification_run.run_verification(
                contract, repo_root=repo_root, observer=observer
            )

            self.assertEqual(
                [
                    ("suite", verification_models.CHECK_ROLE_GATE),
                    ("focused", verification_models.CHECK_ROLE_DIAGNOSTIC),
                ],
                [
                    (event.name, event.role)
                    for tag, event in events
                    if tag == "finished"
                ],
            )

    def test_run_verification_with_partial_observer_only_fires_set_callback(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            (repo_root / "present.txt").write_text("hi\n", encoding="utf-8")
            contract = self._contract(
                checks=(contracts.FileExistsCheck(name="present", path="present.txt"),)
            )
            finished_events: list[verification_models.CheckFinishedEvent] = []
            observer = verification_models.VerificationObserver(
                on_check_started=None,
                on_check_finished=finished_events.append,
            )

            verification_run.run_verification(
                contract, repo_root=repo_root, observer=observer
            )

            self.assertEqual(1, len(finished_events))
            self.assertEqual("present", finished_events[0].name)

    def test_run_verification_without_observer_matches_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            (repo_root / "present.txt").write_text("hi\n", encoding="utf-8")
            contract = self._contract(
                checks=(contracts.FileExistsCheck(name="present", path="present.txt"),)
            )

            result = verification_run.run_verification(contract, repo_root=repo_root)

            self.assertTrue(result.passed)
            self.assertEqual(1, len(result.checks))

    def test_run_verification_propagates_observer_callback_exceptions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            (repo_root / "present.txt").write_text("hi\n", encoding="utf-8")
            contract = self._contract(
                checks=(contracts.FileExistsCheck(name="present", path="present.txt"),)
            )

            class _Boom(RuntimeError):
                pass

            def _explode(_event: verification_models.CheckStartedEvent) -> None:
                raise _Boom("observer error")

            observer = verification_models.VerificationObserver(
                on_check_started=_explode
            )

            with self.assertRaises(_Boom):
                verification_run.run_verification(
                    contract, repo_root=repo_root, observer=observer
                )
