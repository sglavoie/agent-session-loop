"""Terminal audit attribution of workspace activity to mutation issues."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    assurance_ledger,
    assurance_models_findings,
    assurance_models_inbox,
    assurance_projection,
    supervisor_audit_vocabulary,
)
from tests.support_asl_assurance_lifecycle import MUTATION_INVARIANT_KEY, RUN_ID
from tests.support_asl_assurance_lifecycle_terminal import TerminalAuditFixture


class TerminalAuditMutationTests(TerminalAuditFixture):
    """Unattributed workspace activity is availability, never a critical breach."""

    def test_unattributed_activity_publishes_availability_not_a_critical_breach(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent

            summary = self._audit(history, self._mutating_auditor(history))

            projection = assurance_projection.read_projection(state_dir=root)
            self.assertEqual("unavailable", summary.state)
            self.assertEqual(
                ["workspace-changed"], [a.outcome for a in summary.attempts]
            )
            self.assertFalse(
                any(
                    i.finding.invariant_key == MUTATION_INVARIANT_KEY
                    for i in projection.issues
                )
            )
            self.assertTrue(summary.issue_ids)
            self.assertEqual(summary.issue_ids, projection.run(RUN_ID).issue_ids)
            for issue in projection.issues:
                self.assertNotEqual("critical", issue.finding.severity)
                self.assertIn("cannot identify who wrote", issue.finding.recommendation)
            outcome = json.loads(
                (history[3] / "supervisor-audit-attempt-1" / "outcome.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                ["sneaked.txt"],
                outcome["workspace_change"]["changed"]["app"]["untracked_added"],
            )
            self.assertEqual(1, len(summary.attempts))
            self.assertEqual(
                len(summary.issue_ids),
                summary.new_issue_count + summary.recurring_issue_count,
            )

    def test_snapshot_activity_does_not_reopen_a_historical_mutation_issue(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            prior = assurance_ledger.append_issue_observation(
                assurance_models_inbox.IssueObservation(
                    run_id="20260809T101112123456Z-1111",
                    finding=assurance_models_findings.Finding(
                        category="audit-integrity",
                        component="supervisor-audit",
                        invariant_key=MUTATION_INVARIANT_KEY,
                        lane="mutation-commit-guards",
                        severity="critical",
                        summary="An earlier auditor changed repository evidence.",
                        recommendation="Confirm the read-only profile is enforced.",
                        evidence=(supervisor_audit_vocabulary.MUTATION_ARTIFACT_NAME,),
                    ),
                    observed_at="2026-08-09T10:11:12+00:00",
                    audit_artifact=supervisor_audit_vocabulary.MUTATION_ARTIFACT_NAME,
                ),
                state_dir=root,
            )
            assurance_ledger.append_record(
                assurance_ledger.KIND_ISSUE_DISPOSITION,
                assurance_models_inbox.Disposition(
                    issue_id=prior.issue_id,
                    kind="resolve",
                    recorded_at="2026-08-09T10:12:12+00:00",
                ),
                state_dir=root,
            )

            summary = self._audit(history, self._mutating_auditor(history))

            self.assertNotIn(prior.issue_id, summary.issue_ids)
            issue = assurance_projection.read_projection(state_dir=root).issue(
                prior.issue_id
            )
            self.assertEqual("resolved", issue.state)
            self.assertEqual(1, issue.occurrence_count)
            self.assertEqual(0, summary.recurring_issue_count)


if __name__ == "__main__":
    unittest.main()
