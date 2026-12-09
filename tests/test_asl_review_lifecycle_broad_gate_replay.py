"""Broad-gate environment replay, fresh-review supersession and v2 review artifacts."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

from agent_session_loop import (
    plans_content_hash,
    plans_models,
    plans_readiness,
    review,
)
from tests.review_lifecycle_base import RunReviewHarnessLifecycleBase
from tests.support import (
    _structured_review_finding,
)

ASL_TEST_LANE = "integration"


class RunReviewBroadGateReplayTests(RunReviewHarnessLifecycleBase):
    def _environment_replay_plan(self) -> plans_models.SessionFile:
        def gate(name: str, variable: str) -> dict[str, object]:
            return {
                "type": "command",
                "name": name,
                "review_replay": True,
                "argv": [
                    sys.executable,
                    "-c",
                    "import os, signal, sys; "
                    "os.kill(os.getppid(), signal.SIGINT) "
                    "if os.environ.get('ASI37_INTERRUPT') else None; "
                    f"sys.exit(0 if os.environ.get({variable!r}) else 1)",
                ],
            }

        return self._setup_review_with_broad_gate_waiting_for_repair(
            replay_checks=[
                gate("passing", "ASI37_PASS_ALWAYS"),
                gate("first", "ASI37_PASS_FIRST"),
                gate("second", "ASI37_PASS_SECOND"),
            ]
        )

    def _replay_environment(
        self, *, resume: bool = False, **environment: str
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        completed, payload = self._run(
            mode="success-with-review",
            review_harness="claude",
            extra_env={
                "FAKE_CODEX_REVIEW_OUTCOMES": "all-clear",
                "ASI37_PASS_ALWAYS": "1",
                **environment,
            },
            resume=resume,
        )
        assert payload is not None
        return completed, payload

    def test_resume_retries_only_the_remaining_checks(self) -> None:
        self._environment_replay_plan()
        first, opened = self._replay_environment()
        self.assertEqual(1, first.returncode, first.stderr)
        self.assertEqual("pending", opened["review_verification"]["status"])

        second, partial = self._replay_environment(resume=True, ASI37_PASS_FIRST="1")
        self.assertEqual(1, second.returncode, second.stderr)
        self.assertEqual([], partial["turns"])
        self.assertTrue(partial["review_completed"])
        self.assertEqual(
            ["broad:1:first", "broad:1:second"],
            partial["review_verification"]["requested_checks"],
        )
        self.assertEqual(
            ["broad:1:second"],
            [check["name"] for check in partial["review_verification"]["checks"]],
        )

        cancelled, paused = self._replay_environment(resume=True, ASI37_INTERRUPT="1")
        self.assertEqual(130, cancelled.returncode, cancelled.stderr)
        self.assertEqual([], paused["turns"])
        self.assertTrue(paused["review_completed"])
        self.assertEqual("all-clear", paused["review_verdict"]["outcome"])
        self.assertEqual("interrupted", paused["pause_reason"])
        self.assertEqual(
            partial["review_verification"]["checks"],
            paused["review_verification"]["checks"],
        )

        final, finished = self._replay_environment(resume=True, ASI37_PASS_SECOND="1")
        self.assertEqual(0, final.returncode, final.stderr)
        self.assertEqual([], finished["turns"])
        self.assertTrue(finished["review_completed"])
        self.assertEqual("passed", finished["review_verification"]["status"])
        self.assertEqual(
            ["broad:1:second"], finished["review_verification"]["requested_checks"]
        )

    def test_repository_drift_earns_a_fresh_review(self) -> None:
        original = self._environment_replay_plan()
        first, _opened = self._replay_environment()
        self.assertEqual(1, first.returncode, first.stderr)
        (self.repo_root / "README.md").write_text("changed since the review\n")
        self._assert_fresh_review_supersedes(original)

    def test_review_artifact_edit_earns_a_fresh_review(self) -> None:
        original = self._environment_replay_plan()
        first, _opened = self._replay_environment()
        self.assertEqual(1, first.returncode, first.stderr)
        artifact = self.plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME
        artifact.write_text(artifact.read_text() + "\n", encoding="utf-8")
        self._assert_fresh_review_supersedes(original)

    def test_source_contract_edit_earns_a_fresh_review(self) -> None:
        original = self._environment_replay_plan()
        first, _opened = self._replay_environment()
        self.assertEqual(1, first.returncode, first.stderr)
        session = self.plan_dir / "session-1.md"
        session.write_text(
            session.read_text().replace("ASI37_PASS_FIRST", "ASI37_PASS_ALWAYS"),
            encoding="utf-8",
        )
        plans_readiness.write_readiness_metadata(
            self.plan_dir,
            plans_models.ReadinessMetadata(
                state="loop-ready",
                readiness_sha256=plans_content_hash.stable_readiness_sha256(
                    self.plan_dir
                ),
                checked_at="2026-06-19T00:00:00Z",
            ),
        )
        self._assert_fresh_review_supersedes(original)

    def _assert_fresh_review_supersedes(
        self, original: plans_models.SessionFile
    ) -> None:
        final, finished = self._replay_environment(
            resume=True, ASI37_PASS_FIRST="1", ASI37_PASS_SECOND="1"
        )
        self.assertEqual(0, final.returncode, final.stderr)
        [turn] = finished["turns"]
        self.assertNotEqual(original.session_id.value, turn["session_id"])
        self.assertEqual("claude", turn["harness"])
        self.assertEqual("superseded", finished["review_verification"]["status"])

    def test_v2_review_missing_structured_artifact_pauses_run(self) -> None:
        review_session = self._setup_complete_plan_with_pending_review()
        # Valid markdown review, but no final-review.json: the generated v2
        # contract must fail closed.
        (self.plan_dir / review.FINAL_REVIEW_FILENAME).write_text(
            self._valid_final_review_body(), encoding="utf-8"
        )

        completed, payload = self._run(review_harness="claude")

        self.assertEqual(1, completed.returncode)
        self.assertTrue(payload["paused"])
        self.assertEqual("verify-failed", payload["pause_reason"])
        self.assertFalse(payload["review_completed"])
        # The turn ran, so the run attests it — but attestation reads the
        # verdict under the same artifact requirement the run enforced, so a
        # verdict already refused as invalid is never projected back.
        self.assertEqual(review_session.id, payload["review_session_executed"])
        self.assertIsNone(payload["review_verdict"])
        self.assertIsNone(payload["review_artifact_sha256"])
        self.assertNotIn("acceptance", payload["turns"][0]["verification"])
        review_text = review_session.path.read_text(encoding="utf-8")
        self.assertIn("- **Status**: pending", review_text)

    def test_v2_review_contradictory_structured_artifact_pauses_run(
        self,
    ) -> None:
        review_session = self._setup_complete_plan_with_pending_review()
        (self.plan_dir / review.FINAL_REVIEW_FILENAME).write_text(
            "## Findings\n"
            "- High issue in agent_session_loop/runner.py.\n"
            "- Context in tests/test_agent_session_loop.py.\n"
            "- Context in docs/agent-session-loop.md.\n"
            "Status: 1 Findings (1 high, 0 med, 0 low)\n",
            encoding="utf-8",
        )
        # All-clear artifact contradicts the findings status line.
        (self.plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME).write_text(
            json.dumps({"version": 2, "outcome": "all-clear", "findings": []}),
            encoding="utf-8",
        )

        completed, payload = self._run(review_harness="claude")

        self.assertEqual(1, completed.returncode)
        self.assertTrue(payload["paused"])
        self.assertEqual("verify-failed", payload["pause_reason"])
        self.assertFalse(payload["review_completed"])
        review_text = review_session.path.read_text(encoding="utf-8")
        self.assertIn("- **Status**: pending", review_text)

    def test_v2_review_incomplete_artifact_fails_runner_deep_validation(
        self,
    ) -> None:
        # A finding whose verification check is structurally present but not a
        # valid contract check passes the standalone contract gate and must be
        # caught by the runner's shared-module validation.
        review_session = self._setup_complete_plan_with_pending_review()
        (self.plan_dir / review.FINAL_REVIEW_FILENAME).write_text(
            "## Findings\n"
            "- High issue in agent_session_loop/runner.py.\n"
            "- Context in tests/test_agent_session_loop.py.\n"
            "- Context in docs/agent-session-loop.md.\n"
            "Status: 1 Findings (1 high, 0 med, 0 low)\n",
            encoding="utf-8",
        )
        finding = _structured_review_finding(
            verification_checks=[{"type": "bogus", "name": "not-a-check"}]
        )
        (self.plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME).write_text(
            json.dumps({"version": 2, "outcome": "findings", "findings": [finding]}),
            encoding="utf-8",
        )

        completed, payload = self._run(review_harness="claude")

        self.assertEqual(1, completed.returncode)
        self.assertTrue(payload["paused"])
        self.assertEqual("verify-failed", payload["pause_reason"])
        self.assertEqual(
            "malformed-review-artifact",
            payload["pause_details"]["failure_reason"],
        )
        self.assertFalse(payload["review_completed"])
        review_text = review_session.path.read_text(encoding="utf-8")
        self.assertIn("- **Status**: pending", review_text)
        self.assertIn("review verdict validation failed", review_text)
