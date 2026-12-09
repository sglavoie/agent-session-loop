"""Readiness gate own-lock handling, state writes and the reopened-plan re-gate.

The boundary contract and gate ordering live in ``tests/test_asl_readiness_gate.py``.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import (
    plans_content_hash,
    plans_models,
    plans_readiness,
    plans_snapshot,
    preflight_models,
    readiness_gate,
    readiness_gate_reopen,
    readiness_gate_repair,
    run_persistence,
    state,
)
from tests.support import write_plan

ASL_TEST_PORTABLE = True


class _RecordingPersistence(run_persistence._RunPersistence):
    """A real handle over a temp directory that also records what it wrote."""

    def __init__(self) -> None:
        super().__init__(write_state=False)
        self.state_writes: list[dict[str, Any]] = []

    def write_state(self, payload: dict[str, Any]) -> None:
        self.state_writes.append(dict(payload))


class OwnLockTests(unittest.TestCase):
    """A run never refuses to start because it started."""

    def _lock_info(self, path: Path, pid: int | None) -> state.LockInfo:
        return state.LockInfo(
            path=path,
            pid=pid,
            plan_dir="/plan",
            created_at="2026-09-01T00:00:00Z",
            stale=False,
            reason="held",
            raw={},
        )

    def _report(
        self, findings: tuple[preflight_models.PreflightFinding, ...]
    ) -> preflight_models.PreflightReport:
        return preflight_models.PreflightReport(
            plan_dir=Path("/plan"),
            findings=findings,
            readiness=None,
            expected_readiness_sha256="0" * 64,
        )

    def test_our_own_lock_finding_is_dropped(self) -> None:
        import os

        lock_path = Path("/state/run.lock")
        report = self._report(
            (
                preflight_models.PreflightFinding(
                    severity="red",
                    category="env-lock",
                    message="held",
                    path=str(lock_path),
                ),
            )
        )

        stripped = readiness_gate_repair._strip_own_lock_findings(
            report, lock_info=self._lock_info(lock_path, os.getpid())
        )

        self.assertEqual((), stripped.findings)

    def test_another_process_lock_survives(self) -> None:
        import os

        lock_path = Path("/state/run.lock")
        report = self._report(
            (
                preflight_models.PreflightFinding(
                    severity="red",
                    category="env-lock",
                    message="held",
                    path=str(lock_path),
                ),
            )
        )

        stripped = readiness_gate_repair._strip_own_lock_findings(
            report, lock_info=self._lock_info(lock_path, os.getpid() + 1)
        )

        self.assertEqual(report.findings, stripped.findings)

    def test_an_unrelated_finding_returns_the_same_report_object(self) -> None:
        report = self._report(
            (
                preflight_models.PreflightFinding(
                    severity="red", category="env-harness", message="broken"
                ),
            )
        )

        stripped = readiness_gate_repair._strip_own_lock_findings(
            report, lock_info=self._lock_info(Path("/state/run.lock"), None)
        )

        self.assertIs(report, stripped)


class ReadinessStateWriteTests(unittest.TestCase):
    """The one durable write that leaves the run directory."""

    def setUp(self) -> None:
        self.tmp_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.plan_dir = self.tmp_dir / "plan"
        write_plan(self.plan_dir, ("complete", "pending"))

    def test_a_write_stamps_the_plan_s_own_structural_digest(self) -> None:
        success, error = readiness_gate.write_readiness_state(
            self.plan_dir, "loop-ready"
        )

        self.assertTrue(success)
        self.assertIsNone(error)
        metadata = plans_readiness.read_readiness_metadata(self.plan_dir)
        self.assertEqual("loop-ready", metadata.state)
        self.assertEqual(
            plans_content_hash.stable_readiness_sha256(self.plan_dir),
            metadata.readiness_sha256,
        )

    def test_an_expected_digest_is_recorded_verbatim(self) -> None:
        readiness_gate.write_readiness_state(
            self.plan_dir, "running", expected_sha256="a" * 64
        )

        self.assertEqual(
            "a" * 64,
            plans_readiness.read_readiness_metadata(self.plan_dir).readiness_sha256,
        )

    def test_a_failure_is_reported_rather_than_raised(self) -> None:
        success, error = readiness_gate.write_readiness_state(
            self.tmp_dir / "absent", "loop-ready"
        )

        self.assertFalse(success)
        self.assertIsNotNone(error)

    def test_the_refresh_is_a_no_op_for_an_inactive_lifecycle(self) -> None:
        persistence = _RecordingPersistence()
        payload: dict[str, Any] = {}

        readiness_gate._refresh_active_readiness_state(
            payload, self.plan_dir, persistence
        )

        self.assertEqual({}, payload)
        self.assertEqual([], persistence.state_writes)

    def test_the_refresh_records_the_moment_it_succeeded(self) -> None:
        persistence = _RecordingPersistence()
        payload: dict[str, Any] = {"readiness_state_active": True}

        readiness_gate._refresh_active_readiness_state(
            payload, self.plan_dir, persistence
        )

        self.assertEqual("running", payload["readiness_state_current"])
        self.assertIsNone(payload["readiness_state_refresh_error"])
        self.assertIn("readiness_state_refreshed_at", payload)
        self.assertEqual(1, len(persistence.state_writes))

    def test_a_refused_refresh_records_the_error_and_holds_its_state(self) -> None:
        persistence = _RecordingPersistence()
        payload: dict[str, Any] = {"readiness_state_active": True}

        readiness_gate._refresh_active_readiness_state(
            payload, self.tmp_dir / "absent", persistence
        )

        self.assertNotIn("readiness_state_current", payload)
        self.assertIsNotNone(payload["readiness_state_refresh_error"])
        self.assertEqual(1, len(persistence.state_writes))

    def test_the_final_state_reads_the_run_s_verdict_then_the_plan(self) -> None:
        snapshot = plans_snapshot.inspect_plan(self.plan_dir)
        write_plan(self.plan_dir, ("complete", "complete"))
        finished = plans_snapshot.inspect_plan(self.plan_dir)

        self.assertEqual(
            "reviewed",
            readiness_gate._final_readiness_state({"paused": True}, finished),
        )
        self.assertEqual(
            "reviewed", readiness_gate._final_readiness_state({"ok": False}, finished)
        )
        self.assertEqual(
            "complete", readiness_gate._final_readiness_state({"ok": True}, finished)
        )
        self.assertEqual(
            "loop-ready", readiness_gate._final_readiness_state({"ok": True}, snapshot)
        )


class ReopenedPlanGateTests(unittest.TestCase):
    """Plan growth is re-gated rather than grandfathered."""

    def setUp(self) -> None:
        self.tmp_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.plan_dir = self.tmp_dir / "plan"

    def _snapshot(self, statuses: tuple[str, ...]) -> plans_models.PlanSnapshot:
        write_plan(self.plan_dir, statuses)
        return plans_snapshot.inspect_plan(self.plan_dir)

    def test_a_plan_within_budget_is_authorized(self) -> None:
        gate = readiness_gate_reopen._reopened_plan_gate_payload(
            self._snapshot(("complete", "pending")),
            max_pending_sessions=1,
            repair_session_ids=[],
        )

        self.assertTrue(gate["ok"])
        self.assertEqual(1, gate["pending_sessions"])
        self.assertEqual(2, gate["total_sessions"])

    def test_growth_past_the_budget_is_refused(self) -> None:
        gate = readiness_gate_reopen._reopened_plan_gate_payload(
            self._snapshot(("pending", "pending", "pending")),
            max_pending_sessions=1,
            repair_session_ids=["2.1", "2.2"],
        )

        self.assertFalse(gate["ok"])
        self.assertEqual(["2.1", "2.2"], gate["repair_session_ids"])
        self.assertEqual("env-turn-budget", gate["findings"][0]["category"])

    def test_the_trigger_tells_an_audit_which_growth_asked(self) -> None:
        snapshot = self._snapshot(("complete", "pending"))

        repairs = readiness_gate_reopen._reopened_plan_gate_payload(
            snapshot, max_pending_sessions=1, repair_session_ids=["2.1"]
        )
        appended = readiness_gate_reopen._reopened_plan_gate_payload(
            snapshot,
            max_pending_sessions=1,
            repair_session_ids=[],
            trigger="review_session_created",
        )

        self.assertNotEqual(repairs["trigger"], appended["trigger"])
        self.assertEqual("review_session_created", appended["trigger"])


if __name__ == "__main__":
    unittest.main()
