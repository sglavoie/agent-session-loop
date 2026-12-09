"""Agent audit identity decisions and fail-closed identity handling."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    assurance_ledger,
    assurance_projection,
    supervisor_audit_agent,
)
from agent_session_loop.assurance_models_findings import Finding
from agent_session_loop.assurance_models_inbox import IssueObservation
from agent_session_loop.assurance_models_summary import AuditAttempt
from tests import support_supervisor_audit_checks as checks_support
from tests.support_supervisor_audit import RUN_ID, RunHistoryFixture, ScriptedAuditor


class AgentIdentityDecisionTests(RunHistoryFixture, unittest.TestCase):
    """Every finding states one identity, and only from the supplied catalog."""

    _lanes = checks_support.AgentAuditEngineFixture._lanes
    _finding = checks_support.AgentAuditEngineFixture._finding
    _reply = checks_support.AgentAuditEngineFixture._reply
    _role = checks_support.AgentAuditEngineFixture._role
    _run = checks_support.AgentAuditEngineFixture._run
    _self_reviewed = checks_support.AgentAuditEngineFixture._self_reviewed

    def _open_issue(self, state_dir: Path, *, invariant: str) -> str:
        """Open one canonical issue in the ledger the audit will read."""
        record = assurance_ledger.append_issue_observation(
            IssueObservation(
                run_id=RUN_ID,
                finding=Finding(
                    category="identity",
                    component="workspace-registry",
                    invariant_key=invariant,
                    lane="identity-authority",
                    severity="medium",
                    summary="The registry disagreed with the manifest.",
                    recommendation="Re-derive the registry from the manifest.",
                    evidence=("supervisor-audit-input.json",),
                ),
                observed_at="2026-08-01T00:00:00+00:00",
            ),
            state_dir=state_dir,
        )
        assert record.issue_id is not None
        return record.issue_id

    def _rejected(
        self, history: tuple[Path, Path, Path, Path], **identity: object
    ) -> AuditAttempt:
        bundle = self._bundle(history)
        locator = bundle.evidence[0].locator
        auditor = ScriptedAuditor(
            self._reply(
                self._lanes(locator, {"identity-authority": "fail"}),
                [self._finding(locator, **identity)],
            )
        )
        outcome = self._run(history, auditor, bundle=bundle)
        self.assertFalse(outcome.agent_covered)
        return outcome.attempts[0]

    def test_a_finding_without_an_identity_decision_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            bundle = self._bundle(history)
            locator = bundle.evidence[0].locator
            finding = self._finding(locator)
            del finding["identity"]
            auditor = ScriptedAuditor(self._reply(self._lanes(locator), [finding]))

            outcome = self._run(history, auditor, bundle=bundle)

            self.assertFalse(outcome.agent_covered)
            self.assertEqual("malformed-output", outcome.attempts[0].outcome)
            self.assertIn("exactly one 'identity' object", outcome.attempts[0].detail)

    def test_an_identity_decision_outside_the_two_choices_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            attempt = self._rejected(
                self._history(Path(tmp)), identity={"decision": "merge"}
            )

            self.assertEqual("malformed-output", attempt.outcome)
            self.assertIn("existing, new", attempt.detail)

    def test_an_identity_object_with_an_unknown_key_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            attempt = self._rejected(
                self._history(Path(tmp)),
                identity={"decision": "new", "confidence": 0.9},
            )

            self.assertEqual("malformed-output", attempt.outcome)
            self.assertIn("unknown key(s) confidence", attempt.detail)

    def test_a_new_allocation_request_may_not_name_an_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            attempt = self._rejected(
                self._history(Path(tmp)),
                identity={"decision": "new", "issue_id": "ASI-1"},
            )

            self.assertEqual("malformed-output", attempt.outcome)
            self.assertIn("must name no 'issue_id'", attempt.detail)

    def test_a_malformed_issue_id_never_reaches_the_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            attempt = self._rejected(
                self._history(Path(tmp)),
                identity={"decision": "existing", "issue_id": "the registry one"},
            )

            self.assertEqual("malformed-output", attempt.outcome)
            self.assertIn("must name the 'issue_id'", attempt.detail)

    def test_an_invented_issue_id_is_refused_as_an_invalid_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._open_issue(history[2], invariant="identity.first")

            attempt = self._rejected(
                history, identity={"decision": "existing", "issue_id": "ASI-4242"}
            )

            self.assertEqual("invalid-reference", attempt.outcome)
            self.assertIn("ASI-4242", attempt.detail)
            self.assertIn("does not list", attempt.detail)

    def test_a_merged_away_issue_id_is_not_selectable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            source = self._open_issue(history[2], invariant="identity.source")
            target = self._open_issue(history[2], invariant="identity.target")
            assurance_projection.record_merge(source, target, state_dir=history[2])

            attempt = self._rejected(
                history, identity={"decision": "existing", "issue_id": source}
            )

            self.assertEqual("invalid-reference", attempt.outcome)
            self.assertIn("merged away", attempt.detail)

    def test_a_catalog_selection_is_accepted_and_carried_with_its_finding(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            issue_id = self._open_issue(history[2], invariant="identity.known")
            bundle = self._bundle(history)
            locator = bundle.evidence[0].locator
            auditor = ScriptedAuditor(
                self._reply(
                    self._lanes(locator, {"identity-authority": "fail"}),
                    [
                        self._finding(
                            locator,
                            identity={"decision": "existing", "issue_id": issue_id},
                        )
                    ],
                )
            )

            outcome = self._run(history, auditor, bundle=bundle)

            self.assertTrue(outcome.agent_covered)
            self.assertIsNotNone(outcome.agent)
            assert outcome.agent is not None
            finding, decision = outcome.agent.decisions[0]
            self.assertEqual("identity.agent-observed-drift", finding.invariant_key)
            self.assertEqual("existing", decision.decision)
            self.assertEqual(issue_id, decision.issue_id)
            self.assertFalse(decision.is_new)

    def test_a_new_allocation_request_is_carried_without_an_issue_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            bundle = self._bundle(history)
            locator = bundle.evidence[0].locator
            auditor = ScriptedAuditor(
                self._reply(
                    self._lanes(locator, {"identity-authority": "fail"}),
                    [self._finding(locator)],
                )
            )

            outcome = self._run(history, auditor, bundle=bundle)

            assert outcome.agent is not None
            _, decision = outcome.agent.decisions[0]
            self.assertTrue(decision.is_new)
            self.assertIsNone(decision.issue_id)

    def test_a_v1_answer_carries_no_identity_and_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            bundle = self._bundle(history)
            locator = bundle.evidence[0].locator
            body = json.dumps(
                {
                    "schema_version": 1,
                    "lanes": self._lanes(locator),
                    "findings": [],
                }
            )
            auditor = ScriptedAuditor(f"```json\n{body}\n```\n")

            outcome = self._run(history, auditor, bundle=bundle)

            self.assertFalse(outcome.agent_covered)
            self.assertEqual("malformed-output", outcome.attempts[0].outcome)
            self.assertIn(
                f"schema_version {supervisor_audit_agent.AGENT_OUTPUT_SCHEMA_VERSION}",
                outcome.attempts[0].detail,
            )

    def test_an_identity_rejection_keeps_the_deterministic_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._self_reviewed(history)
            bundle = self._bundle(history)
            locator = bundle.evidence[0].locator
            auditor = ScriptedAuditor(
                self._reply(
                    self._lanes(locator),
                    [
                        self._finding(
                            locator,
                            identity={"decision": "existing", "issue_id": "ASI-77"},
                        )
                    ],
                )
            )

            outcome = self._run(history, auditor, bundle=bundle)

            self.assertFalse(outcome.agent_covered)
            self.assertEqual("unavailable", outcome.audit.state)
            self.assertEqual("invalid-reference", outcome.audit.reason)
            self.assertTrue(outcome.audit.findings)
            statuses = {lane.lane: lane.status for lane in outcome.audit.lanes}
            self.assertEqual("fail", statuses["verification-review-independence"])

    def test_the_prompt_supplies_the_catalog_with_its_digest_and_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            issue_id = self._open_issue(history[2], invariant="identity.listed")
            catalog = supervisor_audit_agent.read_agent_catalog(history[2])

            prompt = supervisor_audit_agent.build_audit_prompt(
                self._bundle(history), catalog=catalog
            )

            self.assertIn(catalog.digest, prompt)
            self.assertIn(f'"issue_id":"{issue_id}"', prompt)
            self.assertIn('"omitted":0', prompt)
            self.assertLess(
                prompt.index("Every finding carries exactly one `identity` object"),
                prompt.index(catalog.digest),
            )

    def test_the_retry_repeats_the_catalog_and_the_identity_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            issue_id = self._open_issue(history[2], invariant="identity.listed")
            bundle = self._bundle(history)
            locator = bundle.evidence[0].locator
            auditor = ScriptedAuditor(
                self._reply(
                    self._lanes(locator, {"identity-authority": "fail"}),
                    [
                        self._finding(
                            locator,
                            identity={"decision": "existing", "issue_id": "ASI-9001"},
                        )
                    ],
                ),
                self._reply(self._lanes(locator)),
            )

            outcome = self._run(history, auditor, bundle=bundle)
            retry = auditor.prompts[1]

            self.assertTrue(outcome.agent_covered)
            self.assertIn("Your previous answer was rejected", retry)
            self.assertIn("ASI-9001", retry)
            self.assertIn(
                "An ID it does not list cannot be selected no matter where you saw it",
                retry,
            )
            self.assertIn(f'"issue_id":"{issue_id}"', retry)
            self.assertNotIn("identity.agent-observed-drift", retry)

    def test_an_unreadable_ledger_supplies_the_empty_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            (state_dir / assurance_ledger.LEDGER_FILE_NAME).mkdir(parents=True)

            catalog = supervisor_audit_agent.read_agent_catalog(state_dir)

            self.assertEqual(supervisor_audit_agent.EMPTY_AGENT_CATALOG, catalog)
            self.assertEqual((), catalog.entries)

    def test_a_missing_ledger_is_an_empty_catalog_rather_than_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            catalog = supervisor_audit_agent.read_agent_catalog(Path(tmp) / "absent")

            self.assertEqual((), catalog.entries)
            self.assertEqual((), catalog.omitted)


if __name__ == "__main__":
    unittest.main()
