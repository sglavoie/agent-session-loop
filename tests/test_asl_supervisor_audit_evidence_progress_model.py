"""Evidence bundle write-guard anomalies, progress journal, and model projection."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    artifacts,
    plans_progress,
    supervisor_audit_evidence_constants,
)
from tests import support_supervisor_audit_evidence as evidence_support


class EvidenceBundleProgressModelTests(evidence_support.EvidenceBundleFixture):
    """The audit input bundle indexes the journal and projects observed models."""

    def test_an_unjudgeable_write_guard_makes_its_turn_anomalous(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._history(Path(tmp))
            self._rewrite_result(
                run_dir,
                status_result="complete",
                workspace_write_guard={
                    "passed": False,
                    "violations": [],
                    "unavailable": {"app": {"reason": "unreadable"}},
                },
            )

            payload = self._collect(workspace, plan_dir, state_dir, run_dir).payload

            self.assertTrue(payload["turns"][0]["anomalous"])

    def test_the_progress_journal_is_indexed_with_its_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._history(Path(tmp))
            journal = plans_progress.progress_path(plan_dir)
            journal.write_text("# Progress Journal\n\n## Session 1\n", encoding="utf-8")

            bundle = self._collect(workspace, plan_dir, state_dir, run_dir)
            entry = bundle.payload["plan"]["progress"]
            indexed = {reference.locator: reference for reference in bundle.evidence}

            self.assertTrue(entry["available"])
            self.assertIn(entry["reference"], indexed)
            self.assertEqual(
                artifacts.sha256_hex(journal.read_bytes()),
                indexed[entry["reference"]].digest,
            )

    def test_a_missing_progress_journal_is_recorded_as_an_omission(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._collect(*self._history(Path(tmp))).payload
            entry = payload["plan"]["progress"]

            self.assertFalse(entry["available"])
            self.assertEqual(
                supervisor_audit_evidence_constants.REASON_MISSING, entry["reason"]
            )
            self.assertTrue(
                any(
                    omission["section"] == "plan"
                    and omission["reason"]
                    == supervisor_audit_evidence_constants.REASON_MISSING
                    for omission in payload["omissions"]
                )
            )

    def test_the_observed_model_is_projected_beside_the_configured_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._history(Path(tmp))
            self._rewrite_state(
                state_dir,
                model="native CLI default",
                model_source="unresolved",
                observed_model="claude-opus-5",
                observed_model_source="harness_reported",
            )

            section = self._collect(workspace, plan_dir, state_dir, run_dir).payload[
                "state"
            ]

            self.assertEqual("native CLI default", section["model"])
            self.assertEqual("unresolved", section["model_source"])
            self.assertEqual("native CLI default", section["requested_model"])
            self.assertEqual("unresolved", section["requested_model_source"])
            self.assertEqual("claude-opus-5", section["observed_model"])
            self.assertEqual("harness_reported", section["observed_model_source"])

    def test_the_per_role_model_projection_reaches_the_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._history(Path(tmp))
            self._rewrite_state(
                state_dir,
                model="native CLI default",
                model_source="unresolved",
                model_projection=[
                    {
                        "session_kind": "implementation",
                        "harness": "claude",
                        "requested_model": "native CLI default",
                        "requested_model_source": "unresolved",
                        "observed_models": ["claude-opus-5"],
                        "turns": 3,
                        "model": "claude-opus-5",
                        "model_source": "harness_reported",
                    }
                ],
            )

            section = self._collect(workspace, plan_dir, state_dir, run_dir).payload[
                "state"
            ]

            # An audit that saw only the unresolved request could not tell that
            # the run's own turns had already answered the question.
            self.assertEqual(
                [("implementation", "claude-opus-5", "harness_reported")],
                [
                    (record["session_kind"], record["model"], record["model_source"])
                    for record in section["model_projection"]
                ],
            )

    def test_a_run_without_a_projection_records_an_empty_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            section = self._collect(*self._history(Path(tmp))).payload["state"]

            self.assertEqual([], section["model_projection"])


if __name__ == "__main__":
    unittest.main()
