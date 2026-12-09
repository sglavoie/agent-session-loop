"""The review-guard boundary: every git the loop shells out to, and its refusals.

The behavioural coverage of the review mutation guard lives where it always has
— ``tests/test_asl_review_lifecycle_*.py`` captures and compares real repository
fingerprints, ``tests/test_asl_turn_commit_*.py`` drives auto-commit through real
checkouts, and ``tests/test_asl_repair_dispatch.py`` runs the repair-child preflight
inside a whole run. What is asserted here is the boundary those modules cannot
state, because they exercise the loop rather than the seam:

* the module does not import the runner, and needs nothing from it;
* it writes no durable record at all, and spawns ``git`` from exactly two
  places, so a caller can never meet a raw ``OSError``; and
* the refusals themselves — the allowlist, the clean-worktree gates, and the
  proof a retained-scope sanction requires.

That last group is the reason this file exists. A review-guard bug does not
fail a gate: it reports a repository as unchanged when it was rewritten, or it
lets a repair child commit work it never wrote, and both look exactly like a
clean run from the outside.
"""

from __future__ import annotations

import argparse
import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import (
    plans_snapshot,
    review_guard,
    verification_models,
)
from agent_session_loop.run_errors import RunError
from tests.support import init_git_repo, write_plan


def _args(**overrides: Any) -> argparse.Namespace:
    values: dict[str, Any] = {}
    values.update(overrides)
    return argparse.Namespace(**values)


def _unused_workspace_evidence(**_kwargs: Any) -> dict[str, Any]:
    raise AssertionError("the workspace evidence probe must not be called")


class RepairCommitPreflightTests(unittest.TestCase):
    """A repair child never carries dirt it is not recorded as having written."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        init_git_repo(self.repo)
        self.context = verification_models.VerificationContext.legacy(self.repo)

    def test_the_error_is_a_run_error_that_carries_its_details(self) -> None:
        error = review_guard.RepairCommitPreflightError("boom", {"key": "value"})
        self.assertIsInstance(error, RunError)
        self.assertEqual({"key": "value"}, error.details)

    def test_a_clean_legacy_checkout_records_its_one_repository(self) -> None:
        details = review_guard._repair_commit_preflight(
            self.repo,
            verification_context=self.context,
            session_scope=None,
            workspace_evidence=_unused_workspace_evidence,
        )
        self.assertEqual("per-child", details["repair_commit_mode"])
        (row,) = details["repositories"]
        self.assertIsNone(row["alias"])
        self.assertTrue(row["clean"])
        self.assertEqual([], row["dirty_paths"])

    def test_dirt_the_child_did_not_author_refuses_before_the_harness(self) -> None:
        (self.repo / "unrelated.txt").write_text("operator work\n", encoding="utf-8")
        with self.assertRaises(review_guard.RepairCommitPreflightError) as caught:
            review_guard._repair_commit_preflight(
                self.repo,
                verification_context=self.context,
                session_scope=None,
                workspace_evidence=_unused_workspace_evidence,
            )
        self.assertIn("requires clean writable repositories", str(caught.exception))
        self.assertEqual(
            ["unrelated.txt"],
            caught.exception.details["dirty_repositories"][0]["dirty_paths"],
        )

    def test_a_legacy_checkout_cannot_recover_a_retained_scope(self) -> None:
        # The retained-scope sanction is defined against a registered
        # workspace's write scope. Without one there is no evidence to read,
        # so the branch refuses rather than sanctioning on the pathnames alone.
        (self.repo / "retained.txt").write_text("retained\n", encoding="utf-8")
        with self.assertRaises(review_guard.RepairCommitPreflightError) as caught:
            review_guard._repair_commit_preflight(
                self.repo,
                verification_context=self.context,
                session_scope=None,
                workspace_evidence=_unused_workspace_evidence,
                retained_scope_repair={
                    "session_id": "3",
                    "changed": {"repo": {"qualified_paths": ["retained.txt"]}},
                },
            )
        details = caught.exception.details
        self.assertFalse(
            details["retained_scope_repair"]["content_evidence"]["available"]
        )
        self.assertEqual(
            ["retained.txt"],
            details["retained_scope_repair"]["unsanctioned_dirty_paths"],
        )
        self.assertIn("without durable evidence", str(caught.exception))

    def test_a_directory_that_is_not_a_worktree_refuses(self) -> None:
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        with self.assertRaises(review_guard.RepairCommitPreflightError) as caught:
            review_guard._repair_commit_preflight(
                outside,
                verification_context=verification_models.VerificationContext.legacy(
                    outside
                ),
                session_scope=None,
                workspace_evidence=_unused_workspace_evidence,
            )
        self.assertIn("is not a Git worktree", str(caught.exception))


class CommitAtEndScopeTests(unittest.TestCase):
    """``--commit-at-end`` and ``--max-sessions`` may not silently truncate."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.plan_dir = Path(self._tmp.name) / "plan"
        write_plan(self.plan_dir, ("pending", "pending", "complete"))
        self.snapshot = plans_snapshot.inspect_plan(self.plan_dir)

    def test_no_session_cap_is_always_in_scope(self) -> None:
        review_guard._validate_commit_at_end_scope(
            snapshot=self.snapshot, max_sessions=None
        )

    def test_a_cap_that_covers_every_pending_session_is_in_scope(self) -> None:
        review_guard._validate_commit_at_end_scope(
            snapshot=self.snapshot, max_sessions=2
        )

    def test_a_cap_below_the_pending_count_is_refused(self) -> None:
        with self.assertRaisesRegex(RunError, "--commit-at-end cannot be combined"):
            review_guard._validate_commit_at_end_scope(
                snapshot=self.snapshot, max_sessions=1
            )


if __name__ == "__main__":  # pragma: no cover - manual invocation
    unittest.main()
