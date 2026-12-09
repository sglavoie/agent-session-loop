"""Deterministic checks for passed verifications and retried turns."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import events, supervisor_audit_checks
from tests import support_supervisor_audit_checks as checks_support
from tests.support_supervisor_audit import RUN_ID


class DeterministicRetryCheckTests(checks_support.DeterministicCheckFixture):
    """A retried turn is superseded; an unretried anomaly still contradicts success."""

    def test_a_verification_that_passed_over_a_failed_gate_is_a_finding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._write_events(
                history[2],
                [
                    ("run_started", {"run_id": RUN_ID}),
                    (
                        events.VERIFICATION_CHECK_FINISHED_EVENT,
                        {
                            "run_id": RUN_ID,
                            "turn_index": 1,
                            "name": "tests",
                            "kind": "command",
                            "status": "fail",
                            "returncode": 1,
                            "failure_reason": "command-failed",
                        },
                    ),
                    (
                        events.VERIFICATION_FINISHED_EVENT,
                        {
                            "run_id": RUN_ID,
                            "turn_index": 1,
                            "passed": True,
                            "executed_count": 1,
                            "passed_count": 0,
                            "gate_count": 1,
                            "diagnostic_count": 0,
                        },
                    ),
                    (events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}),
                ],
            )

            _, results = self._audit(history)
            findings = supervisor_audit_checks.findings_from_results(results.values())

            self.assertEqual("pass", results["unclassified-anomalies"].status)
            self.assertEqual("fail", results["verification-outcomes"].status)
            self.assertIn(
                "verification.failure-accounting",
                [item.invariant_key for item in findings],
            )

    def test_a_retried_turn_does_not_contradict_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._write_retry_pair(history)

            bundle, results = self._audit(history)
            findings = supervisor_audit_checks.findings_from_results(results.values())

            self.assertTrue(bundle.payload["turns"][0]["anomalous"])
            self.assertEqual("pass", results["misleading-success"].status)
            self.assertNotIn(
                "observability.success-is-earned",
                [item.invariant_key for item in findings],
            )

    def test_an_unretried_anomalous_turn_still_contradicts_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_result(history[3])
            payload.update(
                {"session_id": "01", "turn_index": 1, "status_result": "blocked"}
            )
            self._write_result(history[3] / "turn-0001-01", payload)

            _, results = self._audit(history)

            self.assertEqual("fail", results["misleading-success"].status)
            self.assertIn(
                "recorded an anomalous result", results["misleading-success"].detail
            )

    def test_a_retry_does_not_excuse_a_write_scope_breach(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._write_retry_pair(
                history,
                first={
                    "workspace_write_guard": {
                        "passed": False,
                        "write_aliases": ["app", "other"],
                        "authorized_aliases": ["app"],
                        "violations": [{"alias": "other"}],
                        "unavailable": {},
                    }
                },
            )

            _, results = self._audit(history)

            self.assertEqual("fail", results["misleading-success"].status)
            self.assertIn(
                "exceeded its declared write scope",
                results["misleading-success"].detail,
            )

    def test_supersession_survives_the_retry_being_shed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._write_retry_pair(history)

            bundle, _ = self._audit(history)
            first = bundle.payload["turns"][0]

            self.assertEqual("turn-0002-01", first["superseded_by"])
            self.assertNotIn("superseded_by", bundle.payload["turns"][1])
            results = self._checks_without_the_retry(bundle)
            self.assertEqual("pass", results["misleading-success"].status)

    def test_an_unretried_anomalous_turn_is_never_stamped_superseded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_result(history[3])
            payload.update(
                {"session_id": "01", "turn_index": 1, "status_result": "blocked"}
            )
            self._write_result(history[3] / "turn-0001-01", payload)

            bundle, _ = self._audit(history)

            self.assertNotIn("superseded_by", bundle.payload["turns"][0])
            results = self._checks_without_the_retry(bundle)
            self.assertEqual("fail", results["misleading-success"].status)


if __name__ == "__main__":
    unittest.main()
