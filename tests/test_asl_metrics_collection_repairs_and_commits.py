"""Workflow metrics: verification repair, paused-work commits and review cycles.

Split from tests/test_asl_metrics_collection.py."""

from __future__ import annotations

from agent_session_loop import assurance_projection as assurance_projection
from agent_session_loop import (
    events,
)
from tests.asl_metrics_support import (
    MetricsCollectionBase,
    _append_event,
    _iso,
    _make_state_dir,
    _write_turn_result,
)

ASL_TEST_PORTABLE = True


class MetricsRepairAndReviewTests(MetricsCollectionBase):
    def test_verification_repair_success_tracks_later_completion(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-e")
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=6),
            name="run_paused",
            payload={
                "reason": "verify-failed",
                "details": {"session": "2", "verification_repair_exhausted": False},
            },
        )
        _write_turn_result(
            state_dir,
            run_id="run-1",
            turn_index=2,
            session_id="2",
            started_at=_iso(self.now, hours_ago=5),
            finished_at=_iso(self.now, hours_ago=4.9),
        )
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=4),
            name="run_paused",
            payload={
                "reason": "verify-failed",
                "details": {"session": "3", "verification_repair_exhausted": True},
            },
        )
        report = self._collect()
        repair = report.verification_repair
        self.assertEqual(2, repair["verify_failed_pauses"])
        self.assertEqual(1, repair["repair_exhausted_pauses"])
        self.assertEqual(2, repair["sessions_with_verify_failures"])
        self.assertEqual(1, repair["sessions_repaired"])
        self.assertEqual(0.5, repair["repair_success_rate"])

    def test_paused_work_commits_are_counted(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-settled")
        for hours_ago, result in ((6, "committed"), (5, "no-changes"), (4, "failed")):
            _append_event(
                state_dir,
                created_at=_iso(self.now, hours_ago=hours_ago),
                name=events.PAUSED_WORK_COMMITTED_EVENT,
                payload={
                    "run_id": "run-1",
                    "session_id": "2",
                    "guard": "paused-work-commit",
                    "pause_reason": "verify-failed",
                    "commit_mode": "per-session",
                    "result": result,
                },
            )
        # Outside the window: a settlement older than the window is not this
        # window's evidence, exactly like every other counted event.
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=24 * 9),
            name=events.PAUSED_WORK_COMMITTED_EVENT,
            payload={"run_id": "run-0", "result": "committed"},
        )
        # A settlement that recorded no result still counts as one, under the
        # same "unknown" bucket every other grouped counter uses.
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=3),
            name=events.PAUSED_WORK_COMMITTED_EVENT,
            payload={"run_id": "run-1"},
        )

        report = self._collect()
        repair = report.verification_repair
        self.assertEqual(4, repair["paused_work_commits"])
        self.assertEqual(
            {"committed": 1, "failed": 1, "no-changes": 1, "unknown": 1},
            repair["paused_work_commits_by_result"],
        )
        # The settlement is not a pause and not a verification failure; it must
        # not move the counters that answer those questions.
        self.assertEqual(0, report.pauses["total"])
        self.assertEqual(0, repair["verify_failed_pauses"])
        self.assertEqual(0, repair["repair_exhausted_pauses"])
        # The event is activity, so the directory is not skipped as dormant.
        self.assertEqual(1, report.state_dirs_active)

    def test_no_settlement_reports_an_empty_breakdown_not_a_missing_key(
        self,
    ) -> None:
        report = self._collect()
        self.assertEqual(0, report.verification_repair["paused_work_commits"])
        self.assertEqual(
            {}, report.verification_repair["paused_work_commits_by_result"]
        )

    def test_review_cycles_aggregate_dispositions_and_findings(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-f")
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=4),
            name="review_cycle",
            payload={
                "disposition": "repairs-materialized",
                "introduced_findings": ["finding:aa", "finding:bb"],
                "closed_findings": [],
                "repeated_findings": [],
                "repair_session_ids": ["3.1"],
            },
        )
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=2),
            name="review_cycle",
            payload={
                "disposition": "all-clear",
                "introduced_findings": [],
                "closed_findings": ["finding:aa", "finding:bb"],
                "repeated_findings": [],
                "repair_session_ids": [],
            },
        )
        report = self._collect()
        cycles = report.review_cycles
        self.assertEqual(2, cycles["cycles_recorded"])
        self.assertEqual(
            {"all-clear": 1, "repairs-materialized": 1}, cycles["by_disposition"]
        )
        self.assertEqual(1, cycles["repairs_materialized"])
        self.assertEqual(2, cycles["findings_introduced"])
        self.assertEqual(2, cycles["findings_closed"])
        self.assertEqual(0, cycles["findings_repeated"])
