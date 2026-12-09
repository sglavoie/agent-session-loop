"""Review verdict command exit status and structured-artifact enforcement."""

import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from agent_session_loop import review
from tests.support import write_completed_review_plan, write_plan
from tests.support_asl_review_verdict import ReviewVerdictFixture

ASL_TEST_LANE = "integration"


class ReviewVerdictExitStatusTests(ReviewVerdictFixture):
    """Drive the review verdict command's CLI entry point."""

    def test_from_args_json_round_trips_and_rejects_malformed_plan(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))
            self._write_review(plan_dir, f"body\n{review.REVIEW_STATUS_ALL_CLEAR}\n")

            args = argparse.Namespace(
                plan_dir=str(plan_dir), state_dir=str(state_dir), json=True
            )
            out = io.StringIO()
            with redirect_stdout(out):
                code = review.review_verdict_from_args(args)
            self.assertEqual(0, code)
            payload = json.loads(out.getvalue())
            self.assertEqual("review-verdict", payload["command"])
            self.assertTrue(payload["ok"])

            missing = argparse.Namespace(
                plan_dir=str(Path(tmp) / "nope"),
                state_dir=str(state_dir),
                json=True,
            )
            err_out = io.StringIO()
            with redirect_stdout(err_out):
                code = review.review_verdict_from_args(missing)
            self.assertEqual(1, code)
            err_payload = json.loads(err_out.getvalue())
            self.assertFalse(err_payload["ok"])
            self.assertEqual("plan-not-found", err_payload["reason"])

            # A plan that exists but cannot be read keeps its own reason.
            (Path(tmp) / "empty").mkdir()
            malformed = argparse.Namespace(
                plan_dir=str(Path(tmp) / "empty"),
                state_dir=str(state_dir),
                json=True,
            )
            err_out = io.StringIO()
            with redirect_stdout(err_out):
                code = review.review_verdict_from_args(malformed)
            self.assertEqual(1, code)
            self.assertEqual("malformed-plan", json.loads(err_out.getvalue())["reason"])

    def test_from_args_exit_status_tracks_verdict_validity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"

            # Valid all-clear → ok, exit 0.
            clear_dir = Path(tmp) / "clear"
            write_plan(clear_dir, ("complete",))
            self._write_review(clear_dir, f"body\n{review.REVIEW_STATUS_ALL_CLEAR}\n")
            code, payload = self._run_from_args(clear_dir, state_dir)
            self.assertEqual(0, code)
            self.assertTrue(payload["ok"])
            self.assertEqual("all-clear", payload["outcome"])

            # Valid findings → ok, exit 0.
            findings_dir = Path(tmp) / "findings"
            write_plan(findings_dir, ("complete",))
            self._write_review(
                findings_dir,
                "body\nStatus: 1 Findings (1 high, 0 med, 0 low)\n",
                artifact=self._artifact(),
            )
            code, payload = self._run_from_args(findings_dir, state_dir)
            self.assertEqual(0, code)
            self.assertTrue(payload["ok"])
            self.assertEqual("findings", payload["outcome"])

            # Missing review → non-ok, exit 1.
            missing_dir = Path(tmp) / "missing"
            write_plan(missing_dir, ("complete",))
            code, payload = self._run_from_args(missing_dir, state_dir)
            self.assertEqual(1, code)
            self.assertFalse(payload["ok"])
            self.assertEqual(review.REVIEW_REASON_MISSING, payload["reason"])

            # Malformed review → non-ok, exit 1.
            malformed_dir = Path(tmp) / "malformed"
            write_plan(malformed_dir, ("complete",))
            self._write_review(malformed_dir, "no status line here\n")
            code, payload = self._run_from_args(malformed_dir, state_dir)
            self.assertEqual(1, code)
            self.assertEqual(review.REVIEW_REASON_MALFORMED, payload["reason"])

            # Contradictory artifact → non-ok, exit 1.
            contra_dir = Path(tmp) / "contra"
            write_plan(contra_dir, ("complete",))
            self._write_review(
                contra_dir,
                f"body\n{review.REVIEW_STATUS_ALL_CLEAR}\n",
                artifact=self._artifact(),
            )
            code, payload = self._run_from_args(contra_dir, state_dir)
            self.assertEqual(1, code)
            self.assertEqual(
                review.REVIEW_REASON_CONTRADICTORY_ARTIFACT, payload["reason"]
            )

    def test_generated_v2_review_without_artifact_reports_missing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            # A completed generated v2 review with an all-clear Markdown
            # verdict but the structured artifact removed.
            write_completed_review_plan(plan_dir, [])
            (plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME).unlink()

            code, payload = self._run_from_args(plan_dir, state_dir)

            self.assertEqual(1, code)
            self.assertFalse(payload["ok"])
            self.assertEqual(review.REVIEW_REASON_MISSING_ARTIFACT, payload["reason"])
            self.assertIn(
                review.FINAL_REVIEW_ARTIFACT_FILENAME,
                payload["next_steps"][0],
            )

    def test_legacy_v1_markdown_only_review_stays_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_completed_review_plan(plan_dir, [])
            # Downgrade the generated review session to legacy v1 (base marker
            # only) and drop the structured artifact: v1 reviews are
            # Markdown-only, so the all-clear verdict must remain valid.
            session_two = plan_dir / "session-2.md"
            body = session_two.read_text(encoding="utf-8")
            body = body.replace(review.review_session_version_marker() + "\n", "")
            session_two.write_text(body, encoding="utf-8")
            (plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME).unlink()

            code, payload = self._run_from_args(plan_dir, state_dir)

            self.assertEqual(0, code)
            self.assertTrue(payload["ok"], payload)
            self.assertEqual("all-clear", payload["outcome"])
            self.assertEqual([], payload["next_steps"])

    def test_pending_v2_review_still_requires_artifact_after_bump(
        self,
    ) -> None:
        # Enforcement is pinned to STRUCTURED_REVIEW_MIN_VERSION, so a review
        # session written before the generated-version bump keeps requiring
        # final-review.json instead of silently degrading to Markdown-only.
        self.assertLess(
            review.STRUCTURED_REVIEW_MIN_VERSION,
            review.GENERATED_REVIEW_SESSION_VERSION,
        )
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_completed_review_plan(plan_dir, [])
            session_two = plan_dir / "session-2.md"
            body = session_two.read_text(encoding="utf-8").replace(
                review.review_session_version_marker(),
                review.review_session_version_marker(
                    review.STRUCTURED_REVIEW_MIN_VERSION
                ),
            )
            session_two.write_text(body, encoding="utf-8")
            self.assertEqual(
                review.STRUCTURED_REVIEW_MIN_VERSION,
                review.review_session_marker_version(body),
            )
            (plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME).unlink()

            code, payload = self._run_from_args(plan_dir, state_dir)

            self.assertEqual(1, code)
            self.assertEqual(review.REVIEW_REASON_MISSING_ARTIFACT, payload["reason"])


if __name__ == "__main__":
    unittest.main()
