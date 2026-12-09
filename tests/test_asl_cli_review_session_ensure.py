"""Ensure-generated-review-session helper tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    contracts,
    plans_files,
    plans_handoff,
    review,
    review_session_contract,
    review_session_files,
    verification_run,
)
from tests.support import (
    write_plan,
)


class EnsureReviewSessionTests(unittest.TestCase):
    def test_ensure_generated_review_session_creates_new_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp)
            write_plan(plan_dir, ("complete", "pending"))

            session_file, created = (
                review_session_files.ensure_generated_review_session(
                    plan_dir, review_harness="claude"
                )
            )

            self.assertTrue(created)
            self.assertEqual("3", session_file.session_id.value)
            self.assertEqual(
                plans_files.canonicalize_path(plan_dir / "session-3.md"),
                session_file.path,
            )
            self.assertTrue(
                review_session_contract.is_generated_review_session_file(
                    session_file.path
                )
            )
            status = plans_handoff.read_session_status(session_file)
            self.assertEqual("pending", status.status)

    def test_ensure_generated_review_session_reuses_pending_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp)
            write_plan(plan_dir, ("complete",))

            first_file, first_created = (
                review_session_files.ensure_generated_review_session(
                    plan_dir, review_harness="claude"
                )
            )
            second_file, second_created = (
                review_session_files.ensure_generated_review_session(
                    plan_dir, review_harness="claude"
                )
            )

            self.assertTrue(first_created)
            self.assertFalse(second_created)
            self.assertEqual(first_file.session_id, second_file.session_id)
            self.assertEqual(first_file.path, second_file.path)

    def test_ensure_generated_review_session_appends_after_completed_review(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp)
            write_plan(plan_dir, ("complete",))
            first_file, _ = review_session_files.ensure_generated_review_session(
                plan_dir, review_harness="claude"
            )
            completed_body = first_file.path.read_text(encoding="utf-8").replace(
                "- **Status**: pending", "- **Status**: complete"
            )
            first_file.path.write_text(completed_body, encoding="utf-8")

            second_file, created = review_session_files.ensure_generated_review_session(
                plan_dir, review_harness="claude"
            )

            self.assertTrue(created)
            self.assertNotEqual(first_file.session_id, second_file.session_id)
            self.assertEqual(
                first_file.session_id.components[0] + 1,
                second_file.session_id.components[0],
            )

    def test_ensure_generated_review_session_contract_passes_with_review_text(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp)
            write_plan(plan_dir, ("complete",))

            session_file, _ = review_session_files.ensure_generated_review_session(
                plan_dir, review_harness="claude"
            )
            (plan_dir / review.FINAL_REVIEW_FILENAME).write_text(
                (
                    "## Findings\n"
                    "- Reviewed agent_session_loop/runner.py for generated review "
                    "contracts.\n"
                    "- Checked tests/test_agent_session_loop.py for lifecycle "
                    "coverage.\n"
                    "- Compared docs/agent-session-loop.md for operator-facing "
                    "documentation impact.\n"
                    "Status: All clear, no findings\n"
                ),
                encoding="utf-8",
            )
            (plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME).write_text(
                json.dumps({"version": 2, "outcome": "all-clear", "findings": []}),
                encoding="utf-8",
            )

            contract = contracts.read_completion_contract(
                plan_dir, session_file.session_id
            )
            self.assertIsNotNone(contract)
            result = verification_run.run_verification(contract, repo_root=plan_dir)
            self.assertTrue(result.passed, result.failures)

    def test_ensure_generated_review_session_contract_fails_without_output(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp)
            write_plan(plan_dir, ("complete",))

            session_file, _ = review_session_files.ensure_generated_review_session(
                plan_dir, review_harness="claude"
            )
            (plan_dir / review.FINAL_REVIEW_FILENAME).write_text(
                "   \n\n  \t\n", encoding="utf-8"
            )

            contract = contracts.read_completion_contract(
                plan_dir, session_file.session_id
            )
            self.assertIsNotNone(contract)
            result = verification_run.run_verification(contract, repo_root=plan_dir)
            self.assertFalse(result.passed)

    def test_ensure_generated_review_session_contract_fails_without_status(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp)
            write_plan(plan_dir, ("complete",))

            session_file, _ = review_session_files.ensure_generated_review_session(
                plan_dir, review_harness="claude"
            )
            (plan_dir / review.FINAL_REVIEW_FILENAME).write_text(
                (
                    "## Findings\n"
                    "- Reviewed agent_session_loop/runner.py for generated review "
                    "contracts.\n"
                    "- Checked tests/test_agent_session_loop.py for lifecycle "
                    "coverage.\n"
                    "- Compared docs/agent-session-loop.md for operator-facing "
                    "documentation impact.\n"
                ),
                encoding="utf-8",
            )

            contract = contracts.read_completion_contract(
                plan_dir, session_file.session_id
            )
            self.assertIsNotNone(contract)
            result = verification_run.run_verification(contract, repo_root=plan_dir)
            self.assertFalse(result.passed)

    def test_ensure_generated_review_session_contract_fails_low_effort_output(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp)
            write_plan(plan_dir, ("complete",))

            session_file, _ = review_session_files.ensure_generated_review_session(
                plan_dir, review_harness="claude"
            )
            (plan_dir / review.FINAL_REVIEW_FILENAME).write_text(
                "Looks good overall.\nNo issues found.\n", encoding="utf-8"
            )

            contract = contracts.read_completion_contract(
                plan_dir, session_file.session_id
            )
            self.assertIsNotNone(contract)
            result = verification_run.run_verification(contract, repo_root=plan_dir)
            self.assertFalse(result.passed)


if __name__ == "__main__":
    unittest.main()
