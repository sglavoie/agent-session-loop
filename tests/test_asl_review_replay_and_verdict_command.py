"""Generated review replay and review verdict command tests."""

import argparse
import io
import json
import shlex
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from agent_session_loop import (
    contracts,
    events,
    plans_session_ids,
    review,
    review_session_body,
    review_session_contract,
    review_session_files,
    state,
)
from tests.support import (
    _contract_block,
    write_plan,
)
from tests.support_asl_review_verdict import ReviewVerdictFixture

ASL_TEST_LANE = "integration"


class GeneratedReviewReplayTests(unittest.TestCase):
    """Replay generated review sessions."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.plan_dir = Path(self._tmp.name) / "plan"

    def _write_replay_plan(self) -> None:
        durable = json.dumps(
            {
                "type": "file_exists",
                "name": "durable-readme",
                "path": "README.md",
                "baseline_expectation": "fail",
                "review_replay": True,
            }
        )
        historical = json.dumps(
            {
                "type": "command",
                "name": "historical-head",
                "argv": ["git", "rev-parse", "HEAD"],
            }
        )
        dirty_tree = json.dumps(
            {
                "type": "command",
                "name": "session-local-clean-tree",
                "argv": ["git", "diff", "--quiet"],
            }
        )
        write_plan(
            self.plan_dir,
            ("pending", "pending"),
            contracts_by_id={
                "1": _contract_block(
                    ",".join((durable, historical, dirty_tree)), session="1"
                ),
                "2": _contract_block(durable, session="2"),
            },
        )

    def test_broad_review_replays_only_opted_in_durable_gates(self) -> None:
        self._write_replay_plan()

        first = review_session_contract._broad_review_verification_checks(self.plan_dir)
        review_session_files.ensure_generated_review_session(
            self.plan_dir, review_harness="claude"
        )
        second = review_session_contract._broad_review_verification_checks(
            self.plan_dir
        )

        self.assertEqual(first, second)
        self.assertEqual(["broad:1:durable-readme"], [row["name"] for row in first])
        self.assertNotIn("baseline_expectation", first[0])
        self.assertNotIn("review_replay", first[0])
        serialized = json.dumps(first)
        self.assertNotIn("historical-head", serialized)
        self.assertNotIn("session-local-clean-tree", serialized)

    def test_unmarked_suite_replays_but_explicit_exclusion_survives_rendering(
        self,
    ) -> None:
        checks = [
            {"type": "command", "name": "test-ci", "argv": ["just", "testCI"]},
            {
                "type": "command",
                "name": "e2e",
                "argv": ["corepack", "yarn", "test:e2e"],
            },
            {"type": "command", "name": "build", "argv": ["./gradlew", "build"]},
            {"type": "command", "name": "verify", "argv": ["yarn", "verify"]},
            {
                "type": "command",
                "name": "compat",
                "argv": ["corepack", "pnpm", "compat:test"],
            },
            {
                "type": "command",
                "name": "ci-paths",
                "argv": ["go", "test", "./scripts"],
            },
            {
                "type": "command",
                "name": "historical-suite",
                "argv": ["just", "test-history"],
                "review_replay": False,
            },
        ]
        write_plan(
            self.plan_dir,
            ("pending",),
            contracts_by_id={
                "1": _contract_block(
                    ",".join(json.dumps(check) for check in checks), session="1"
                ),
            },
        )
        contract = contracts.read_completion_contract(self.plan_dir, "1")
        self.assertEqual(
            [True, True, True, True, True, True, False],
            [c.review_replay for c in contract.verify.checks],
        )
        excluded = contracts.check_payload(contract.verify.checks[-1])
        self.assertIs(excluded["review_replay"], False)
        replay = review_session_contract._broad_review_verification_checks(
            self.plan_dir
        )
        self.assertEqual(
            [
                "broad:1:test-ci",
                "broad:1:e2e",
                "broad:1:build",
                "broad:1:verify",
                "broad:1:compat",
                "broad:1:ci-paths",
            ],
            [c["name"] for c in replay],
        )

    def test_pending_generated_review_refresh_preserves_lifetime_sections(
        self,
    ) -> None:
        self._write_replay_plan()
        session_id = plans_session_ids.parse_session_id("3")
        current = review_session_body.build_generated_review_session_body(
            session_id,
            review_harness="claude",
            plan_dir=self.plan_dir,
            delta={"mode": review_session_body.REVIEW_SCOPE_FULL, "prior_findings": []},
        )
        old = current.replace(
            review.review_session_version_marker(),
            review.review_session_version_marker(2),
            1,
        ).replace(
            "## Completion Contract",
            "## Ordered repository review base\n\n- preserved-base\n\n"
            "## Completion Contract",
            1,
        )
        old = old.replace(
            "- **Key decisions**: (none yet)",
            "- **Key decisions**: preserve this handoff",
            1,
        )
        old_scope = old.split("## Delta Review Scope", 1)[1].split(
            "## Completion Contract", 1
        )[0]
        old_handoff = old.split("## Handoff", 1)[1]

        refreshed = review_session_contract.refreshed_generated_review_contract(
            old,
            session_id,
            plan_dir=self.plan_dir,
        )

        self.assertIn(review.review_session_version_marker(), refreshed)
        self.assertEqual(
            old_scope,
            refreshed.split("## Delta Review Scope", 1)[1].split(
                "## Completion Contract", 1
            )[0],
        )
        self.assertIn("- preserved-base", refreshed)
        self.assertEqual(old_handoff, refreshed.split("## Handoff", 1)[1])
        contract = contracts.parse_completion_contract(refreshed, session_id="3")
        self.assertEqual(
            [
                "final-review-output-evidence-based",
                "final-review-artifact-consistent",
                "broad:1:durable-readme",
            ],
            [check.name for check in contract.verify.checks],
        )


class ReviewVerdictCommandTests(ReviewVerdictFixture):
    """Drive the review verdict command."""

    def test_all_clear_payload_has_no_findings_and_no_next_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))
            self._write_review(plan_dir, f"body\n{review.REVIEW_STATUS_ALL_CLEAR}\n")

            payload = review.review_verdict_payload(plan_dir, state_dir)

            self.assertTrue(payload["ok"], payload)
            self.assertEqual("review-verdict", payload["command"])
            self.assertEqual("all-clear", payload["outcome"])
            self.assertIsNone(payload["findings"])
            self.assertFalse(payload["summary_truncated"])
            self.assertEqual([], payload["next_steps"])
            self.assertIn("review_resume", payload)

    def test_findings_payload_carries_full_untruncated_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))
            big_body = "detail " * 1000
            self._write_review(
                plan_dir,
                f"{big_body}\nStatus: 1 Findings (1 high, 0 med, 0 low)\n",
                artifact=self._artifact(),
            )

            payload = review.review_verdict_payload(plan_dir, state_dir)

            self.assertTrue(payload["ok"], payload)
            self.assertEqual("findings", payload["outcome"])
            self.assertEqual("F1", payload["findings"][0]["id"])
            # The summary is never truncated by this surface, even well past
            # the helper's bounded excerpt limit.
            self.assertFalse(payload["summary_truncated"])
            self.assertEqual(payload["summary_total_chars"], len(payload["summary"]))
            self.assertGreater(payload["summary_total_chars"], 2000)
            self.assertTrue(payload["next_steps"])

    def test_missing_review_reports_stable_reason_and_generate_step(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))

            payload = review.review_verdict_payload(plan_dir, state_dir)

            self.assertFalse(payload["ok"])
            self.assertEqual(review.REVIEW_REASON_MISSING, payload["reason"])
            self.assertEqual(
                "no final review has been written yet (final-review.md does not exist)",
                payload["error"],
            )
            self.assertEqual("", payload["summary"])
            self.assertEqual(1, len(payload["next_steps"]))
            self.assertIn("--review-harness", payload["next_steps"][0])

    def test_malformed_review_reports_stable_reason_and_correct_step(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))
            self._write_review(plan_dir, "no status line here\n")

            payload = review.review_verdict_payload(plan_dir, state_dir)

            self.assertFalse(payload["ok"])
            self.assertEqual(review.REVIEW_REASON_MALFORMED, payload["reason"])
            self.assertEqual(1, len(payload["next_steps"]))
            self.assertIn(review.FINAL_REVIEW_FILENAME, payload["next_steps"][0])

    def test_malformed_artifact_reports_stable_reason_and_correct_step(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))
            self._write_review(
                plan_dir, "body\nStatus: 1 Findings (1 high, 0 med, 0 low)\n"
            )
            (plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME).write_text(
                "{not json", encoding="utf-8"
            )

            payload = review.review_verdict_payload(plan_dir, state_dir)

            self.assertFalse(payload["ok"])
            self.assertEqual(review.REVIEW_REASON_MALFORMED_ARTIFACT, payload["reason"])
            self.assertIn(
                review.FINAL_REVIEW_ARTIFACT_FILENAME,
                payload["next_steps"][0],
            )

    def test_text_verdict_prints_every_finding_in_full(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))
            self._write_review(
                plan_dir,
                "body\nStatus: 1 Findings (1 high, 0 med, 0 low)\n",
                artifact=self._artifact(),
            )
            args = argparse.Namespace(
                plan_dir=str(plan_dir), state_dir=str(state_dir), json=False
            )
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(0, review.review_verdict_from_args(args))

            text = out.getvalue()
            self.assertIn("Verdict: 1 Findings (1 high, 0 med, 0 low)\n", text)
            self.assertNotIn("Verdict: Status:", text)
            self.assertIn(
                "Findings:\n"
                "  F1 [high] Finding F1 title (repair_group group-1)\n"
                "    Evidence:\n"
                "      - agent_session_loop/runner.py (run_loop)\n"
                "    Explanation:\n"
                "      Explanation for F1.\n"
                "    Done criteria:\n"
                "      - The issue is fixed and covered by a test.\n"
                "    Verification checks:\n"
                "      - verify-F1 (command)\n",
                text,
            )

    def test_non_utf8_event_log_and_review_do_not_crash_the_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))
            self._write_review(plan_dir, f"body\n{review.REVIEW_STATUS_ALL_CLEAR}\n")
            plan_state = state.plan_state_dir(plan_dir, state_dir)
            plan_state.mkdir(parents=True)
            # A stray byte spoils only its own line of the event history.
            (plan_state / events.EVENTS_FILE_NAME).write_bytes(b"\xff\n")

            payload = review.review_verdict_payload(plan_dir, state_dir)
            self.assertTrue(payload["ok"], payload)
            self.assertEqual("all-clear", payload["outcome"])

            # A review that is not UTF-8 reads as malformed, not as a crash.
            (plan_dir / review.FINAL_REVIEW_FILENAME).write_bytes(b"body \xff\n")
            payload = review.review_verdict_payload(plan_dir, state_dir)
            self.assertFalse(payload["ok"])
            self.assertEqual(review.REVIEW_REASON_MALFORMED, payload["reason"])

    def test_missing_review_step_keeps_metacharacter_plan_path_one_arg(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "weird plan dir; echo $HOME"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))

            payload = review.review_verdict_payload(plan_dir, state_dir)

            self.assertEqual(review.REVIEW_REASON_MISSING, payload["reason"])
            command = payload["next_steps"][0]
            # The whitespace/metacharacter plan path round-trips as exactly one
            # argument under shlex.split instead of splitting apart.
            self.assertIn(payload["plan_dir"], shlex.split(command))

    def test_findings_fallback_step_keeps_metacharacter_plan_path_one_arg(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "weird plan dir; echo $HOME"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("complete",))
            # A plain findings review (no generated-review marker, no events)
            # yields no continuation guidance, so the findings-without-guidance
            # fallback command is emitted.
            self._write_review(
                plan_dir,
                "body\nStatus: 1 Findings (1 high, 0 med, 0 low)\n",
                artifact=self._artifact(),
            )

            payload = review.review_verdict_payload(plan_dir, state_dir)

            self.assertEqual("findings", payload["outcome"])
            command = payload["next_steps"][0]
            self.assertIn("--review-harness", command)
            self.assertIn(payload["plan_dir"], shlex.split(command))


if __name__ == "__main__":
    unittest.main()
