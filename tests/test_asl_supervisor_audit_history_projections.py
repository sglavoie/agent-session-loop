"""Turn anomaly, reopened readiness, review attestation, and validator diagnostics."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import (
    events,
)
from tests.support_supervisor_audit import RUN_ID, RunHistoryFixture


class TurnAnomalyClassificationTests(RunHistoryFixture, unittest.TestCase):
    """A clean harness exit cannot conceal a failed gate or a refused turn."""

    def _turn(self, history: tuple[Path, Path, Path, Path]) -> dict[str, Any]:
        return self._bundle(history).payload["turns"][0]

    def test_a_failed_gate_under_a_zero_exit_is_anomalous(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            workspace, _, _, run_dir = history
            turn_dir = run_dir / "turn-0001-01"
            result = self._clean_result(workspace, turn_dir)
            result["verification"] = {
                "passed": False,
                "checks": [{"name": "types", "passed": False, "returncode": 1}],
                "skipped_checks": [],
            }
            self._write_result(turn_dir, result)

            turn = self._turn(history)

            self.assertEqual(0, turn["result"]["returncode"])
            self.assertTrue(turn["anomalous"])

    def test_a_turn_the_guard_refused_is_anomalous(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            workspace, _, state_dir, run_dir = history
            turn_dir = run_dir / "turn-0001-01"
            result = self._clean_result(workspace, turn_dir)
            result["turn_index"] = 1
            result["status_result"] = "complete"
            self._write_result(turn_dir, result)
            self._write_events(
                state_dir,
                [
                    ("run_started", {"run_id": RUN_ID}),
                    (
                        events.TURN_REJECTED_EVENT,
                        {"run_id": RUN_ID, "turn_index": 1, "reopened": True},
                    ),
                    (
                        events.SESSION_REOPENED_EVENT,
                        {"run_id": RUN_ID, "turn_index": 1},
                    ),
                    (events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}),
                ],
            )

            turn = self._turn(history)

            self.assertEqual("complete", turn["result"]["status_result"])
            self.assertTrue(turn["anomalous"])
            self.assertTrue(turn["rejected"])

    def test_a_rejection_naming_another_turn_leaves_this_one_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            workspace, _, state_dir, run_dir = history
            turn_dir = run_dir / "turn-0001-01"
            result = self._clean_result(workspace, turn_dir)
            result["turn_index"] = 1
            self._write_result(turn_dir, result)
            self._write_events(
                state_dir,
                [
                    ("run_started", {"run_id": RUN_ID}),
                    (
                        events.TURN_REJECTED_EVENT,
                        {"run_id": RUN_ID, "turn_index": 7, "reopened": True},
                    ),
                    (events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}),
                ],
            )

            turn = self._turn(history)

            self.assertFalse(turn["anomalous"])
            self.assertNotIn("rejected", turn)

    def test_a_clean_turn_stays_unremarkable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            turn = self._turn(self._history(Path(tmp)))

            self.assertFalse(turn["anomalous"])
            self.assertNotIn("rejected", turn)

    def _deferred_turn(
        self,
        history: tuple[Path, Path, Path, Path],
        *,
        pause_details: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Write a turn whose broad-check failures a findings review deferred."""
        workspace, _, state_dir, run_dir = history
        turn_dir = run_dir / "turn-0002-01"
        turn_dir.mkdir()
        result = self._clean_result(workspace, turn_dir)
        result["turn_index"] = 2
        result["status_result"] = "complete"
        result["verification"] = {
            "passed": False,
            "session": "2",
            "checks": [{"name": "broad:tests", "passed": False, "returncode": 1}],
            "skipped_checks": [],
            "deferred_failures": [{"name": "broad:tests"}],
            "acceptance": {
                "accepted": True,
                "reason": "findings-defer-broad-failures",
                "review_outcome": "findings",
                "deferred_failure_names": ["broad:tests"],
                "deferred_failure_count": 1,
            },
        }
        self._write_result(turn_dir, result)
        state_payload = self._clean_state(workspace)
        records: list[tuple[str, dict[str, Any]]] = [
            ("run_started", {"run_id": RUN_ID})
        ]
        if pause_details is None:
            records.append((events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}))
        else:
            state_payload["ok"] = False
            state_payload["paused"] = True
            state_payload["pause_reason"] = (
                events.PAUSE_REASON_REQUIRED_CHECKS_INCOMPLETE
            )
            state_payload["pause_details"] = pause_details
            records.append(
                (
                    events.RUN_PAUSED_EVENT,
                    {
                        "run_id": RUN_ID,
                        "reason": events.PAUSE_REASON_REQUIRED_CHECKS_INCOMPLETE,
                        "details": pause_details,
                    },
                )
            )
        self._write_state(state_dir, state_payload)
        self._write_events(state_dir, records)
        return self._bundle(history).payload["turns"][1]

    def test_inherited_obligation_indexes_its_own_result_and_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            turn = history[2] / "runs" / "prior" / "turn-0020-session-8"
            turn.mkdir(parents=True)
            stderr = turn / "failed.gz"
            stderr.write_bytes(b"")
            record = {"run_id": "prior", "turn_index": 20, "session_id": "8"}
            self._write_result(
                turn,
                {
                    **record,
                    "verification": {
                        "checks": [
                            {
                                "name": "broad:test",
                                "status": "fail",
                                "stderr_artifact_path": str(stderr),
                            }
                        ]
                    },
                },
            )
            self._deferred_turn(
                history, pause_details={"deferred_unresolved": [record]}
            )
            refs = {item.locator for item in self._bundle(history).evidence}
            for name in ("result.json", "failed.gz"):
                self.assertIn("state/runs/prior/turn-0020-session-8/" + name, refs)

    def test_a_deferral_the_run_never_redeemed_is_anomalous(self) -> None:
        """ASI-15: the exemption dies with the promise that bought it."""
        with tempfile.TemporaryDirectory() as tmp:
            turn = self._deferred_turn(
                self._history(Path(tmp)),
                pause_details={
                    "deferred_unresolved": [
                        {
                            "run_id": RUN_ID,
                            "session_id": "2",
                            "turn_index": 2,
                            "checks": ["broad:tests"],
                            "review_outcome": "findings",
                        }
                    ],
                    "unpassed_verifications": [],
                },
            )

            self.assertEqual(0, turn["result"]["returncode"])
            self.assertTrue(turn["anomalous"])
            self.assertTrue(turn["deferral_unredeemed"])
            self.assertEqual(["broad:tests"], turn["unredeemed_checks"])

    def test_a_deferral_no_pause_disputes_stays_unremarkable(self) -> None:
        """A run that never declared the deferral unresolved keeps the exemption."""
        with tempfile.TemporaryDirectory() as tmp:
            turn = self._deferred_turn(self._history(Path(tmp)), pause_details=None)

            self.assertFalse(turn["anomalous"])
            self.assertNotIn("deferral_unredeemed", turn)

    def test_another_runs_unredeemed_deferral_leaves_this_turn_alone(self) -> None:
        """Turn indexes are per-run, so a foreign entry may not select by one."""
        with tempfile.TemporaryDirectory() as tmp:
            turn = self._deferred_turn(
                self._history(Path(tmp)),
                pause_details={
                    "deferred_unresolved": [
                        {
                            "run_id": "20260101T000000000000Z-0001",
                            "session_id": "2",
                            "turn_index": 2,
                            "checks": ["broad:tests"],
                            "review_outcome": "findings",
                        }
                    ],
                    "unpassed_verifications": [],
                },
            )

            self.assertFalse(turn["anomalous"])
            self.assertNotIn("deferral_unredeemed", turn)


class ReopenedReadinessProjectionTests(RunHistoryFixture, unittest.TestCase):
    """The re-gate verdict that licenses a grown plan has to reach the audit."""

    def _regated_bundle(
        self,
        tmp: str,
        *,
        trigger: str = events.REVIEW_REPAIR_REOPENED_EVENT,
        repair_session_ids: list[str] | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        history = self._history(Path(tmp))
        payload = self._read_state(history[2])
        payload["readiness_gate"] = {"ok": True, "core_skipped": True, "findings": []}
        gate: dict[str, Any] = {
            "trigger": trigger,
            "ok": True,
            "total_sessions": 20,
            "pending_sessions": 3,
            "repair_session_ids": (
                ["7.1", "7.2", "7.3"]
                if repair_session_ids is None
                else repair_session_ids
            ),
            "findings": [],
        }
        gate.update(details or {})
        payload["readiness_gate_reopened"] = gate
        self._write_state(history[2], payload)
        return self._bundle(history).payload

    def test_the_reopen_regate_verdict_reaches_the_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            status = self._regated_bundle(tmp)["status"]

            gate = status["readiness_gate_reopened"]
            self.assertTrue(gate["ok"])
            self.assertEqual(20, gate["total_sessions"])
            self.assertEqual(["7.1", "7.2", "7.3"], gate["repair_session_ids"])
            # The stale gate stays visible beside it: an auditor that sees only
            # core_skipped cannot tell a re-gated plan from an unauthorized one.
            self.assertTrue(status["readiness_gate"]["core_skipped"])

    def test_the_review_append_regate_verdict_reaches_the_audit(self) -> None:
        # Appending a generated review session grows the plan the same way
        # materializing repairs does, and it re-gates under its own trigger.
        # An auditor reading the bundle has to be able to tell which growth
        # the verdict authorized, so the trigger has to survive the projection.
        with tempfile.TemporaryDirectory() as tmp:
            status = self._regated_bundle(
                tmp,
                trigger=events.REVIEW_SESSION_CREATED_EVENT,
                repair_session_ids=[],
                details={"review_session_id": "20"},
            )["status"]

            gate = status["readiness_gate_reopened"]
            self.assertEqual(events.REVIEW_SESSION_CREATED_EVENT, gate["trigger"])
            self.assertNotEqual(events.REVIEW_REPAIR_REOPENED_EVENT, gate["trigger"])
            self.assertTrue(gate["ok"])
            # No repair children grew this plan; the appended review did.
            self.assertEqual([], gate["repair_session_ids"])
            self.assertEqual("20", gate["review_session_id"])
            self.assertTrue(status["readiness_gate"]["core_skipped"])

    def test_a_run_that_never_reopened_projects_no_regate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))

            self.assertNotIn(
                "readiness_gate_reopened", self._bundle(history).payload["status"]
            )


class ReviewAttestationProjectionTests(RunHistoryFixture, unittest.TestCase):
    """A review that ran without committing must still be auditable."""

    def test_the_attested_review_reaches_the_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_state(history[2])
            payload["review_requested"] = True
            payload["review_completed"] = False
            payload["review_skipped_reason"] = None
            payload["review_session_executed"] = "11"
            payload["review_verdict"] = {
                "status_line": "Status: 3 findings",
                "outcome": "findings",
                "total_findings": 3,
                "findings_by_severity": {"medium": 3},
            }
            payload["review_output_sha256"] = "a" * 64
            payload["review_artifact_sha256"] = "b" * 64
            self._write_state(history[2], payload)

            section = self._bundle(history).payload["review"]

            self.assertEqual("11", section["review_session_executed"])
            self.assertFalse(section["review_completed"])
            self.assertIsNone(section["review_skipped_reason"])
            self.assertEqual(3, section["review_verdict"]["total_findings"])
            self.assertEqual("a" * 64, section["review_output_sha256"])
            self.assertEqual("b" * 64, section["review_artifact_sha256"])
