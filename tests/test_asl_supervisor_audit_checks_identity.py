"""Deterministic checks for fingerprints and evidence locators."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import state, supervisor_audit_checks
from tests import support_supervisor_audit_checks as checks_support


class DeterministicCheckIdentityTests(checks_support.DeterministicCheckFixture):
    """Findings stay stable across runs and cite only declared evidence."""

    def test_findings_keep_one_fingerprint_across_relocated_runs(self) -> None:
        fingerprints = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as tmp:
                history = self._history(Path(tmp))
                payload = self._read_state(history[2])
                payload["review_harness"] = payload["harness"]
                self._write_state(history[2], payload)

                _, results = self._audit(history)
                fingerprints.append(
                    [
                        item.fingerprint
                        for item in supervisor_audit_checks.findings_from_results(
                            results.values()
                        )
                    ]
                )

        self.assertEqual(1, len(fingerprints[0]))
        self.assertEqual(fingerprints[0], fingerprints[1])

    def test_every_cited_locator_is_declared_in_the_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            (history[3] / "turn-0001-01" / state.RESULT_FILE_NAME).unlink()

            bundle, results = self._audit(history)
            declared = {reference.locator for reference in bundle.evidence}

            self.assertEqual(
                len(supervisor_audit_checks.DETERMINISTIC_CHECK_SPECS), len(results)
            )
            for result in results.values():
                self.assertTrue(result.evidence, result.check)
                self.assertLessEqual(set(result.evidence), declared, result.check)


if __name__ == "__main__":
    unittest.main()
