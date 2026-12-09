"""Audit planning and run-config persistence."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    events,
    run_entry_resume,
    run_entry_resume_command,
    run_payloads,
    state,
    supervisor_audit,
)
from agent_session_loop.assurance_models_primitives import AssuranceError
from tests.support_supervisor_audit import RUN_ID, namespace, parse


class AuditPlanTests(unittest.TestCase):
    """The enable/skip decision and the assurance object a run starts with."""

    def test_enabled_run_with_a_role_is_pending(self) -> None:
        plan = supervisor_audit.plan_audit(
            namespace(harness="codex", review_harness="claude")
        )

        self.assertEqual("pending", plan.state)
        self.assertIsNone(plan.reason)
        self.assertEqual("claude", plan.role.harness)

    def test_opting_out_skips_without_resolving_a_role(self) -> None:
        plan = supervisor_audit.plan_audit(
            namespace(harness="codex", review_harness="claude", supervisor_audit=False)
        )

        self.assertEqual("skipped", plan.state)
        self.assertEqual(supervisor_audit.REASON_OPTED_OUT, plan.reason)
        self.assertIsNone(plan.role)

    def test_no_independent_role_stays_enabled_and_ends_unavailable(self) -> None:
        plan = supervisor_audit.plan_audit(namespace(harness="codex"))

        self.assertTrue(plan.config.enabled)
        self.assertEqual("unavailable", plan.state)
        self.assertEqual(supervisor_audit.REASON_NO_INDEPENDENT_ROLE, plan.reason)
        self.assertIsNone(plan.role)

    def test_an_equal_unpermitted_pair_is_not_planned_as_unavailable(self) -> None:
        # "No independent role" is a statement about two *permitted* harnesses
        # being the same one. A pair that is outside the vocabulary is a
        # malformed configuration and must raise instead of planning a run
        # whose audit is merely recorded as unavailable.
        with self.assertRaises(AssuranceError):
            supervisor_audit.plan_audit(namespace(harness="gpt", audit_harness="gpt"))

    def test_pending_is_persisted_only_for_an_eligible_run(self) -> None:
        plan = supervisor_audit.plan_audit(
            namespace(harness="codex", review_harness="claude")
        )

        eligible = supervisor_audit.initial_summary(plan, run_id=RUN_ID, eligible=True)
        ineligible = supervisor_audit.initial_summary(
            plan, run_id=RUN_ID, eligible=False
        )

        self.assertEqual("pending", eligible.state)
        self.assertTrue(eligible.eligible)
        self.assertEqual((), eligible.attempts)
        self.assertEqual("skipped", ineligible.state)
        self.assertFalse(ineligible.eligible)
        self.assertEqual(supervisor_audit.REASON_DRY_RUN, ineligible.reason)

    def test_opting_out_is_persisted_as_skipped_immediately(self) -> None:
        summary = supervisor_audit.initial_summary(
            supervisor_audit.plan_audit(
                namespace(harness="codex", supervisor_audit=False)
            ),
            run_id=RUN_ID,
            eligible=True,
        )

        self.assertEqual("skipped", summary.state)
        self.assertTrue(summary.eligible)
        self.assertEqual(supervisor_audit.REASON_OPTED_OUT, summary.reason)
        self.assertEqual((), summary.issue_ids)

    def test_status_lines_name_the_role_or_the_reason(self) -> None:
        pending = supervisor_audit.initial_summary(
            supervisor_audit.plan_audit(
                namespace(harness="codex", review_harness="claude")
            ),
            run_id=RUN_ID,
            eligible=True,
        )
        unavailable = supervisor_audit.initial_summary(
            supervisor_audit.plan_audit(namespace(harness="codex")),
            run_id=RUN_ID,
            eligible=True,
        )

        self.assertEqual(
            "Supervisor audit: pending (claude via review role, 600s per attempt)",
            supervisor_audit.status_line(pending.to_dict()),
        )
        self.assertEqual(
            "Supervisor audit: unavailable (no-independent-role)",
            supervisor_audit.status_line(unavailable.to_dict()),
        )
        self.assertIsNone(supervisor_audit.status_line(None))


class AuditRunConfigPersistenceTests(unittest.TestCase):
    """Persisted run_config, the resume overlay, and command reconstruction."""

    def _run_config(self, tokens: list[str]) -> dict:
        args = parse(["run", "/tmp/plan", *tokens])
        return run_payloads._run_config_payload(
            args, cwd=Path("/tmp"), commit_mode=None
        )

    def test_new_runs_persist_audit_enabled_with_the_default_timeout(self) -> None:
        config = self._run_config([])

        self.assertTrue(config["supervisor_audit"])
        self.assertEqual(600, config["audit_timeout"])
        self.assertIsNone(config["audit_harness"])
        self.assertIsNone(config["audit_harness_model"])
        self.assertIsNone(config["audit_effort"])

    def test_explicit_audit_settings_are_persisted(self) -> None:
        config = self._run_config(
            [
                "--audit-harness",
                "claude",
                "--audit-harness-model",
                "claude-opus-4",
                "--audit-effort",
                "high",
                "--audit-timeout",
                "900",
                "--no-supervisor-audit",
            ]
        )

        self.assertFalse(config["supervisor_audit"])
        self.assertEqual("claude", config["audit_harness"])
        self.assertEqual("claude-opus-4", config["audit_harness_model"])
        self.assertEqual("high", config["audit_effort"])
        self.assertEqual(900, config["audit_timeout"])

    def _seed_state(self, tmp_dir: Path, run_config: dict) -> Path:
        plan_dir = tmp_dir / "plan"
        plan_dir.mkdir(parents=True, exist_ok=True)
        plan_state = state.plan_state_dir(plan_dir, tmp_dir / "state")
        plan_state.mkdir(parents=True, exist_ok=True)
        (plan_state / events.STATE_FILE_NAME).write_text(
            json.dumps({"run_id": RUN_ID, "run_config": run_config}),
            encoding="utf-8",
        )
        return plan_dir

    def test_resume_restores_persisted_audit_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = self._seed_state(
                tmp_dir,
                {
                    "supervisor_audit": True,
                    "audit_harness": "claude",
                    "audit_harness_model": "claude-opus-4",
                    "audit_effort": "high",
                    "audit_timeout": 900,
                },
            )
            tokens = [
                "run",
                str(plan_dir),
                "--resume",
                "--state-dir",
                str(tmp_dir / "state"),
            ]

            args = run_entry_resume._apply_resume_config(parse(tokens), tokens[1:])

            self.assertEqual("claude", args.audit_harness)
            self.assertEqual("claude-opus-4", args.audit_harness_model)
            self.assertEqual("high", args.audit_effort)
            self.assertEqual(900, args.audit_timeout)
            self.assertTrue(args.supervisor_audit)

    def test_explicit_resume_flags_override_persisted_audit_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = self._seed_state(
                tmp_dir,
                {
                    "supervisor_audit": True,
                    "audit_harness": "claude",
                    "audit_timeout": 900,
                },
            )
            tokens = [
                "run",
                str(plan_dir),
                "--resume",
                "--state-dir",
                str(tmp_dir / "state"),
                "--no-supervisor-audit",
                "--audit-timeout",
                "120",
            ]

            args = run_entry_resume._apply_resume_config(parse(tokens), tokens[1:])

            self.assertFalse(args.supervisor_audit)
            self.assertEqual(120, args.audit_timeout)
            # Unpassed flags still rehydrate.
            self.assertEqual("claude", args.audit_harness)

    def test_resume_command_reconstruction_restates_an_explicit_role(self) -> None:
        summary = supervisor_audit.initial_summary(
            supervisor_audit.plan_audit(
                namespace(
                    harness="codex",
                    audit_harness="claude",
                    audit_harness_model="claude-opus-4",
                    audit_effort="high",
                    audit_timeout=900,
                )
            ),
            run_id=RUN_ID,
            eligible=True,
        )

        command = run_entry_resume_command._reconstruct_resume_command(
            "/tmp/plan", None, {"assurance": summary.to_dict()}
        )

        self.assertIn("--audit-harness claude", command)
        self.assertIn("--audit-harness-model claude-opus-4", command)
        self.assertIn("--audit-effort high", command)
        self.assertIn("--audit-timeout 900", command)

    def test_resume_command_reconstruction_restates_an_opt_out(self) -> None:
        summary = supervisor_audit.initial_summary(
            supervisor_audit.plan_audit(
                namespace(harness="codex", supervisor_audit=False)
            ),
            run_id=RUN_ID,
            eligible=True,
        )

        command = run_entry_resume_command._reconstruct_resume_command(
            "/tmp/plan", None, {"assurance": summary.to_dict()}
        )

        self.assertIn("--no-supervisor-audit", command)
        self.assertNotIn("--audit-harness", command)

    def test_reconstruction_leaves_an_inherited_role_to_the_review_flag(self) -> None:
        summary = supervisor_audit.initial_summary(
            supervisor_audit.plan_audit(
                namespace(
                    harness="codex",
                    review_harness="claude",
                    review_harness_model="claude-opus-4",
                )
            ),
            run_id=RUN_ID,
            eligible=True,
        )

        command = run_entry_resume_command._reconstruct_resume_command(
            "/tmp/plan",
            None,
            {"review_harness": "claude", "assurance": summary.to_dict()},
        )

        self.assertIn("--review-harness claude", command)
        self.assertNotIn("--audit-harness ", command)
        # The effective model is restated so the rebuilt role is identical.
        self.assertIn("--audit-harness-model claude-opus-4", command)
        self.assertNotIn("--audit-timeout", command)


if __name__ == "__main__":
    unittest.main()
