"""Deterministic checks for shed retries, skips, pauses, and commit failures."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    events,
    supervisor_audit_checks,
    supervisor_audit_evidence_constants,
    supervisor_audit_evidence_input,
    verification_models,
)
from tests import support_supervisor_audit_checks as checks_support
from tests.support_supervisor_audit import RUN_ID


class DeterministicCheckTests(checks_support.DeterministicCheckFixture):
    """Known failure modes reproduce as findings; a clean run passes every lane."""

    def _events_recording_only_a_skip(self) -> list[tuple[str, dict[str, object]]]:
        """A log whose sole verification record for turn 1 is a skip."""
        return [
            ("run_started", {"run_id": RUN_ID}),
            (
                events.VERIFICATION_CHECK_SKIPPED_EVENT,
                {
                    "run_id": RUN_ID,
                    "turn_index": 1,
                    "name": "diagnose",
                    "kind": "command",
                    "on_failure_of": ["tests"],
                    "reason": verification_models.SKIP_REASON_CONDITION_NOT_MET,
                },
            ),
            (events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}),
        ]

    def test_a_shed_retry_does_not_excuse_a_write_scope_breach(self) -> None:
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

            bundle, _ = self._audit(history)
            results = self._checks_without_the_retry(bundle)

            self.assertEqual("fail", results["misleading-success"].status)
            self.assertIn(
                "exceeded its declared write scope",
                results["misleading-success"].detail,
            )

    def test_an_expected_conditional_skip_does_not_contradict_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_result(history[3])
            payload["verification"] = {
                "passed": True,
                "recipe": {"check_count": 2, "gate_count": 1, "diagnostic_count": 1},
                "checks": [{"name": "tests", "status": "pass", "returncode": 0}],
                "skipped_checks": [
                    {
                        "name": "diagnose",
                        "kind": "command",
                        "on_failure_of": ["tests"],
                        "reason": verification_models.SKIP_REASON_CONDITION_NOT_MET,
                    }
                ],
            }
            self._write_result(history[3] / "turn-0001-01", payload)
            self._write_events(
                history[2],
                [
                    ("run_started", {"run_id": RUN_ID}),
                    (
                        events.VERIFICATION_CHECK_SKIPPED_EVENT,
                        {
                            "run_id": RUN_ID,
                            "turn_index": 1,
                            "name": "diagnose",
                            "kind": "command",
                            "on_failure_of": ["tests"],
                            "reason": verification_models.SKIP_REASON_CONDITION_NOT_MET,
                        },
                    ),
                    (
                        events.VERIFICATION_CHECK_FINISHED_EVENT,
                        {
                            "run_id": RUN_ID,
                            "turn_index": 1,
                            "name": "tests",
                            "kind": "command",
                            "status": "pass",
                            "returncode": 0,
                        },
                    ),
                    (events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}),
                ],
            )

            _, results = self._audit(history)

            self.assertEqual("pass", results["misleading-success"].status)
            self.assertEqual(
                (), supervisor_audit_checks.findings_from_results(results.values())
            )

    def test_a_skipped_required_check_contradicts_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_result(history[3])
            payload["verification"] = {
                "passed": True,
                "recipe": {"check_count": 2, "gate_count": 2, "diagnostic_count": 0},
                "checks": [{"name": "tests", "status": "pass", "returncode": 0}],
                "skipped_checks": [
                    {
                        "name": "lint",
                        "kind": "command",
                        "on_failure_of": [],
                        "reason": "executable-not-found",
                    }
                ],
            }
            self._write_result(history[3] / "turn-0001-01", payload)

            _, results = self._audit(history)

            self.assertEqual("fail", results["misleading-success"].status)
            self.assertIn(
                "without a condition that explains the skip",
                results["misleading-success"].detail,
            )

    def test_a_verification_that_gated_nothing_contradicts_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_result(history[3])
            payload["verification"] = {
                "passed": True,
                "recipe": {"check_count": 1, "gate_count": 0, "diagnostic_count": 1},
                "checks": [],
                "skipped_checks": [
                    {
                        "name": "diagnose",
                        "kind": "command",
                        "on_failure_of": ["tests"],
                        "reason": verification_models.SKIP_REASON_CONDITION_NOT_MET,
                    }
                ],
            }
            self._write_result(history[3] / "turn-0001-01", payload)

            _, results = self._audit(history)

            self.assertEqual("fail", results["misleading-success"].status)
            self.assertIn(
                "nothing gated the changes", results["misleading-success"].detail
            )

    def test_a_log_recording_only_skips_contradicts_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._write_events(history[2], self._events_recording_only_a_skip())

            _, results = self._audit(history)

            self.assertEqual("fail", results["misleading-success"].status)
            self.assertIn(
                "every verification check recorded for turn(s) 1 was skipped",
                results["misleading-success"].detail,
            )

    def test_a_shed_log_cannot_prove_a_verification_gap(self) -> None:
        # Shedding is not neutral for this claim: a skipped record outranks a
        # finished one, so the cap keeps exactly the half of the pair that reads
        # as a coverage gap and drops the half that would refute it.
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._write_events(history[2], self._events_recording_only_a_skip())
            bundle, _ = self._audit(history)

            shed = supervisor_audit_evidence_input.tighten_audit_input(
                bundle, max_bytes=1
            )
            results = {
                result.check: result
                for result in supervisor_audit_checks.run_deterministic_checks(
                    shed.payload
                )
            }

            self.assertTrue(
                any(
                    entry["section"] == "events"
                    and entry["reason"]
                    == supervisor_audit_evidence_constants.REASON_SIZE_CAP
                    for entry in shed.omissions
                )
            )
            self.assertNotIn(
                "was skipped, so nothing gated the changes they made",
                results["misleading-success"].detail,
            )

    def test_a_retryable_pause_accounts_for_the_turn_it_failed_on(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._paused_on_harness_failure(history)

            _, results = self._audit(history)

            self.assertEqual("pass", results["retryable-transport-failure"].status)
            self.assertIn(
                "transport-failed:model-capacity",
                results["retryable-transport-failure"].detail,
            )
            # The turn the run paused on is explained by the pause, so it must
            # not fall through to the catch-all that reports unknown failures.
            self.assertEqual("pass", results["unclassified-anomalies"].status)

    def test_another_sessions_failure_is_not_excused_by_the_pause(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._paused_on_harness_failure(history, also_failed=(9,))

            _, results = self._audit(history)

            self.assertEqual("pass", results["retryable-transport-failure"].status)
            self.assertEqual("fail", results["unclassified-anomalies"].status)
            self.assertIn(
                events.TURN_EXECUTION_FINISHED_EVENT,
                results["unclassified-anomalies"].detail,
            )

    def test_both_records_for_the_paused_turn_are_accounted_for(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._paused_on_harness_failure(
                history,
                also_recorded=(
                    (
                        events.TURN_FINISHED_EVENT,
                        {"run_id": RUN_ID, "session": 12, "returncode": 1},
                    ),
                ),
            )

            _, results = self._audit(history)

            self.assertEqual("pass", results["unclassified-anomalies"].status)

    def test_a_non_turn_failure_is_not_excused_by_the_pause(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._paused_on_harness_failure(
                history,
                also_recorded=(
                    (
                        events.COMMIT_GROUP_FINISHED_EVENT,
                        {"run_id": RUN_ID, "session": 12, "ok": False},
                    ),
                ),
            )

            _, results = self._audit(history)

            # The pause explains one failed turn, not everything the same
            # session touched on its way there.
            self.assertEqual("fail", results["unclassified-anomalies"].status)
            self.assertIn(
                events.COMMIT_GROUP_FINISHED_EVENT,
                results["unclassified-anomalies"].detail,
            )


if __name__ == "__main__":
    unittest.main()
