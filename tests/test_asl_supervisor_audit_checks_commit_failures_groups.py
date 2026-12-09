"""Deterministic checks for commit failures and commit-group resolution."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import (
    events,
)
from tests import support_supervisor_audit_checks as checks_support
from tests.support_supervisor_audit import RUN_ID


class CommitFailureCheckTests(checks_support.DeterministicCheckFixture):
    """A failed or owed commit is reported unless the run accounted for it."""

    def _recorded_commit(
        self, history: tuple[Path, Path, Path, Path], **payload: Any
    ) -> None:
        """Record one commit before the run's terminal record.

        Shaped like ``run_commit._run_asl_commit``'s payload, which writes
        ``success`` and ``status_result`` and no ``ok`` field. A helper that adds
        one grades a record no run emits, and hides that every commit failure but
        ``nonzero-exit`` is reached at exit zero.
        """
        state_dir = history[2]
        run_dir = history[3]
        commit_dir = run_dir / "commit-0001"
        commit_dir.mkdir(exist_ok=True)
        self._write_events(
            state_dir,
            [
                ("run_started", {"run_id": RUN_ID}),
                (
                    events.COMMIT_FINISHED_EVENT,
                    {
                        "run_id": RUN_ID,
                        "commit_index": 1,
                        "artifact_dir": str(commit_dir),
                        **payload,
                    },
                ),
                (events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}),
            ],
        )

    def test_a_failed_commit_is_read_from_the_account_it_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            commit_dir = history[3] / "commit-0001"
            self._recorded_commit(
                history,
                success=False,
                status_result="nonzero-exit",
                returncode=1,
                stderr_path=str(commit_dir / "stderr.log"),
                stderr_chars=64,
            )

            _, results = self._audit(history)

            self.assertEqual("pass", results["commit-failure-accounting"].status)
            self.assertIn(
                "1 of 1 recorded commit(s) failed",
                results["commit-failure-accounting"].detail,
            )
            # The exemption in the catch-all covers exactly what the check above
            # graded, so a commit failure the run explained is not also reported
            # as one nothing classified.
            self.assertEqual("pass", results["unclassified-anomalies"].status)

    def test_a_zero_exit_commit_failure_is_graded_like_any_other(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            # Every commit outcome but nonzero-exit is reached on a clean exit,
            # so a check that selects on the exit code alone reports the run's
            # only failed commit as no failure at all.
            self._recorded_commit(
                history,
                success=False,
                status_result="unchanged-head",
                returncode=0,
            )

            _, results = self._audit(history)

            self.assertEqual("fail", results["commit-failure-accounting"].status)
            self.assertIn(
                "failed without recording why",
                results["commit-failure-accounting"].detail,
            )

    def test_a_zero_exit_commit_failure_that_accounted_for_itself_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            commit_dir = history[3] / "commit-0001"
            self._recorded_commit(
                history,
                success=False,
                status_result="dirty-after-commit",
                returncode=0,
                stderr_path=str(commit_dir / "stderr.log"),
                stderr_chars=32,
            )

            _, results = self._audit(history)

            self.assertEqual("pass", results["commit-failure-accounting"].status)
            self.assertIn(
                "1 of 1 recorded commit(s) failed",
                results["commit-failure-accounting"].detail,
            )
            self.assertEqual("pass", results["unclassified-anomalies"].status)

    def test_a_successful_commit_is_not_read_as_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._recorded_commit(
                history,
                success=True,
                status_result="success",
                returncode=0,
            )

            _, results = self._audit(history)

            self.assertEqual("pass", results["commit-failure-accounting"].status)
            self.assertIn(
                "0 of 1 recorded commit(s) failed",
                results["commit-failure-accounting"].detail,
            )

    def test_a_failed_commit_that_classified_nothing_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._recorded_commit(history, success=False, returncode=1)

            _, results = self._audit(history)

            self.assertEqual("fail", results["commit-failure-accounting"].status)
            self.assertIn(
                "failed without classifying the failure",
                results["commit-failure-accounting"].detail,
            )

    def test_a_commit_outcome_contradicting_its_exit_code_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._recorded_commit(
                history,
                success=False,
                status_result="unchanged-head",
                returncode=1,
                status_error="HEAD did not move",
            )

            _, results = self._audit(history)

            self.assertEqual("fail", results["commit-failure-accounting"].status)
            self.assertIn(
                "recorded unchanged-head against exit 1",
                results["commit-failure-accounting"].detail,
            )

    def test_a_commit_outcome_asl_never_writes_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._recorded_commit(
                history,
                success=False,
                status_result="exploded",
                returncode=1,
                status_error="something else entirely",
            )

            _, results = self._audit(history)

            self.assertEqual("fail", results["commit-failure-accounting"].status)
            self.assertIn(
                "which is no commit outcome ASL writes",
                results["commit-failure-accounting"].detail,
            )

    def test_a_failed_commit_that_recorded_no_reason_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            commit_dir = history[3] / "commit-0001"
            self._recorded_commit(
                history,
                success=False,
                status_result="nonzero-exit",
                returncode=1,
                # An empty stream is a stream nobody can read a reason out of.
                stderr_path=str(commit_dir / "stderr.log"),
                stderr_chars=0,
            )

            _, results = self._audit(history)

            self.assertEqual("fail", results["commit-failure-accounting"].status)
            self.assertIn(
                "failed without recording why",
                results["commit-failure-accounting"].detail,
            )

    def test_a_run_that_ended_owing_commits_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            # A commit failure no longer pauses the run, so the audit is what
            # makes the loss visible to a supervisor at all.
            self._state_with(
                history,
                unresolved_commit_groups=[
                    {
                        "group_id": "g1",
                        "scope": "session",
                        "session_id": "2",
                        "status": "failed",
                        "failed_alias": "app",
                        "remaining_aliases": ["app"],
                        "committed_aliases": [],
                    }
                ],
            )

            _, results = self._audit(history)

            self.assertEqual("fail", results["commit-group-resolution"].status)
            self.assertIn("session 2 in app", results["commit-group-resolution"].detail)

    def test_a_run_that_completed_every_group_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._state_with(
                history,
                unresolved_commit_groups=[],
                commit_groups=[{"group_id": "g1", "status": "complete"}],
            )

            _, results = self._audit(history)

            self.assertEqual("pass", results["commit-group-resolution"].status)
            self.assertIn(
                "reached completion", results["commit-group-resolution"].detail
            )

    def test_a_failed_group_is_read_from_an_older_run_that_names_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            # A run recorded before the field existed still says what it owes,
            # in the group rows themselves.
            self._state_with(
                history,
                commit_groups=[
                    {
                        "group_id": "g1",
                        "status": "failed",
                        "session_id": None,
                        "failed_alias": "app",
                    }
                ],
            )

            _, results = self._audit(history)

            self.assertEqual("fail", results["commit-group-resolution"].status)
            self.assertIn(
                "the end-of-run commit in app",
                results["commit-group-resolution"].detail,
            )

    def test_a_refused_restore_accounts_for_its_own_failed_exit(self) -> None:
        results = self._restore_checks(self._refused_restore_bundle())
        self.assertEqual("pass", results["conversation-restore-refusal"].status)
        self.assertEqual("pass", results["unclassified-anomalies"].status)

    def test_a_refused_restore_does_not_excuse_another_turn(self) -> None:
        bundle = self._refused_restore_bundle()
        bundle["events"]["records"].append(
            {
                "name": events.TURN_EXECUTION_FINISHED_EVENT,
                "payload": {"session": 4, "turn_index": 2, "returncode": 1},
            }
        )
        results = self._restore_checks(bundle)
        self.assertEqual("pass", results["conversation-restore-refusal"].status)
        self.assertEqual("fail", results["unclassified-anomalies"].status)


if __name__ == "__main__":
    unittest.main()
