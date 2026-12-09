"""Workflow metrics aggregation tests: turns, pauses, reviews, assurance."""

from __future__ import annotations

import json

from agent_session_loop import assurance_projection as assurance_projection
from agent_session_loop import (
    events,
    metrics,
    session_overview,
)
from tests.asl_metrics_support import (
    MetricsCollectionBase,
    _append_event,
    _iso,
    _make_state_dir,
    _write_turn_result,
)

ASL_TEST_PORTABLE = True


class MetricsCollectionTests(MetricsCollectionBase):
    def test_empty_state_root_reports_zero_counts(self) -> None:
        report = self._collect()
        self.assertEqual(0, report.state_dirs_scanned)
        self.assertEqual(0, report.turns["total"])
        self.assertEqual(0, report.pauses["total"])
        self.assertEqual(0, report.agent_mux_delivery["total"])
        self.assertIsNone(report.first_pass["first_pass_rate"])
        self.assertIsNone(report.verification_repair["repair_success_rate"])

    def test_missing_state_root_reports_zero_counts(self) -> None:
        report = metrics.collect_metrics(
            state_dir=self.state_root / "absent", since_days=7, now=self.now
        )
        self.assertEqual(0, report.state_dirs_scanned)

    def test_non_plan_children_of_the_state_root_are_not_scanned(self) -> None:
        _make_state_dir(self.state_root, self.tmp_path / "plan-g")
        (self.state_root / "archive" / "entry").mkdir(parents=True)
        report = self._collect()
        self.assertEqual(1, report.state_dirs_scanned)

    def test_rejects_non_positive_since_days(self) -> None:
        with self.assertRaises(ValueError):
            self._collect(since_days=0)

    def test_first_pass_completion_counts_first_turn_success(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-a")
        _write_turn_result(
            state_dir,
            run_id="run-1",
            turn_index=1,
            session_id="1",
            started_at=_iso(self.now, hours_ago=5),
            finished_at=_iso(self.now, hours_ago=4.9),
        )
        _write_turn_result(
            state_dir,
            run_id="run-1",
            turn_index=2,
            session_id="2",
            started_at=_iso(self.now, hours_ago=4),
            finished_at=_iso(self.now, hours_ago=3.9),
            status_result="verify-failed",
        )
        _write_turn_result(
            state_dir,
            run_id="run-1",
            turn_index=3,
            session_id="2",
            started_at=_iso(self.now, hours_ago=3),
            finished_at=_iso(self.now, hours_ago=2.9),
        )
        report = self._collect()
        self.assertEqual(2, report.first_pass["sessions_attempted"])
        self.assertEqual(2, report.first_pass["sessions_completed"])
        self.assertEqual(1, report.first_pass["sessions_completed_first_pass"])
        self.assertEqual(0.5, report.first_pass["first_pass_rate"])
        self.assertEqual(3, report.turns["total"])
        self.assertEqual(1, report.turns["unsuccessful"])
        self.assertEqual(60.0, report.turns["unsuccessful_runtime_seconds"])

    def test_a_failure_before_the_window_still_spoils_first_pass(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-d")
        rejected_path = _write_turn_result(
            state_dir,
            run_id="run-1",
            turn_index=1,
            session_id="1",
            started_at=_iso(self.now, hours_ago=24 * 10),
            finished_at=_iso(self.now, hours_ago=24 * 10 - 0.1),
        )
        # Legacy events used a numeric `session` alias. The retry below shares
        # the session and turn index with this rejected attempt.
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=24 * 10 - 0.1),
            name=events.TURN_REJECTED_EVENT,
            payload={
                "run_id": "run-1",
                "turn_index": 1,
                "session": 1,
                "reason": "verify-failed",
            },
        )
        _write_turn_result(
            state_dir,
            run_id="run-2",
            turn_index=1,
            session_id="1",
            started_at=_iso(self.now, hours_ago=24 * 2),
            finished_at=_iso(self.now, hours_ago=24 * 2 - 0.1),
        )
        for session_id, turn_index in (("2", 1), ("1", 2)):
            _append_event(
                state_dir,
                created_at=_iso(self.now, hours_ago=24 * 2 - 0.1),
                name=events.TURN_REJECTED_EVENT,
                payload={
                    "run_id": "run-2",
                    "session_id": session_id,
                    "turn_index": turn_index,
                    "reason": "unexpected-status-change",
                },
            )
        report = self._collect(since_days=7)
        self.assertEqual(1, report.first_pass["sessions_attempted"])
        self.assertEqual(1, report.first_pass["sessions_completed"])
        self.assertEqual(0, report.first_pass["sessions_completed_first_pass"])
        self.assertEqual(0.0, report.first_pass["first_pass_rate"])
        self.assertEqual(1, report.turns["successful"])
        report = self._collect(since_days=14)
        self.assertEqual(1, report.turns["successful"])
        self.assertEqual(1, report.turns["unsuccessful"])
        self.assertEqual(60.0, report.turns["unsuccessful_runtime_seconds"])
        rows, skipped = session_overview.scan_recent_rows(self.state_root)
        self.assertEqual((), skipped)
        self.assertEqual(
            {"run-1": "verify-failed", "run-2": "complete"},
            {row.run_id: row.status for row in rows},
        )
        self.assertEqual(
            "complete", json.loads(rejected_path.read_text())["status_result"]
        )

    def test_non_finite_or_boolean_durations_add_no_runtime(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-e")
        for index, duration in enumerate((float("inf"), float("nan"), True), 1):
            _write_turn_result(
                state_dir,
                run_id="run-1",
                turn_index=index,
                session_id=str(index),
                started_at=_iso(self.now, hours_ago=3),
                finished_at=_iso(self.now, hours_ago=2.9),
                duration_seconds=duration,
            )
        report = self._collect()
        self.assertEqual(3, report.turns["total"])
        self.assertEqual(0.0, report.turns["successful_runtime_seconds"])
        json.dumps(report.turns, allow_nan=False)

    def test_a_window_past_the_calendar_covers_the_whole_history(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-f")
        _write_turn_result(
            state_dir,
            run_id="run-1",
            turn_index=1,
            session_id="1",
            started_at=_iso(self.now, hours_ago=24 * 400),
            finished_at=_iso(self.now, hours_ago=24 * 400 - 0.1),
        )
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=24 * 400),
            name="run_paused",
            payload={"reason": "verify-failed", "details": {}},
        )
        report = self._collect(since_days=99999999999)
        self.assertEqual(1, report.turns["total"])
        self.assertEqual(1, report.pauses["total"])
        json.dumps(report.to_dict(), allow_nan=False)

    def test_review_turns_do_not_count_toward_first_pass(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-b")
        _write_turn_result(
            state_dir,
            run_id="run-1",
            turn_index=1,
            session_id="3",
            session_kind="review",
            started_at=_iso(self.now, hours_ago=2),
            finished_at=_iso(self.now, hours_ago=1.9),
        )
        report = self._collect()
        self.assertEqual(0, report.first_pass["sessions_attempted"])
        self.assertEqual(1, report.turns["total"])

    def test_turns_outside_window_are_excluded(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-c")
        _write_turn_result(
            state_dir,
            run_id="run-1",
            turn_index=1,
            session_id="1",
            started_at=_iso(self.now, hours_ago=24 * 30),
            finished_at=_iso(self.now, hours_ago=24 * 30 - 0.1),
        )
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=24 * 30),
            name="run_paused",
            payload={"reason": "verify-failed", "details": {}},
        )
        report = self._collect()
        self.assertEqual(0, report.turns["total"])
        self.assertEqual(0, report.pauses["total"])
        self.assertEqual(0, report.state_dirs_active)

    def test_pause_classification_counts_by_reason_and_retryability(self) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-d")
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=3),
            name="run_paused",
            payload={
                "reason": "quota-exhausted",
                "details": {
                    "failure_classification": {
                        "reason": "quota-exhausted",
                        "retryable": False,
                    }
                },
            },
        )
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=2),
            name="run_paused",
            payload={
                "reason": "transport-failed",
                "details": {
                    "failure_classification": {
                        "reason": "transport-failed",
                        "retryable": True,
                    }
                },
            },
        )
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=1),
            name="run_paused",
            payload={"reason": "blocked", "details": {}},
        )
        report = self._collect()
        self.assertEqual(3, report.pauses["total"])
        self.assertEqual(
            {"blocked": 1, "quota-exhausted": 1, "transport-failed": 1},
            report.pauses["by_reason"],
        )
        self.assertEqual(1, report.pauses["classified_never_retry"])
        self.assertEqual(1, report.pauses["classified_retryable"])

    def test_answered_mailbox_wait_does_not_count_as_a_pause(self) -> None:
        state_dir = _make_state_dir(
            self.state_root, self.tmp_path / "plan-mailbox-reply"
        )
        question_id = "00000000-0000-0000-0000-000000000010"
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=2),
            name=events.MAILBOX_EVENT,
            payload={
                "action": events.MAILBOX_ACTION_WAIT_STARTED,
                "question_id": question_id,
                "session_id": "1",
                "turn_index": 1,
            },
        )
        _append_event(
            state_dir,
            created_at=_iso(self.now, hours_ago=1),
            name=events.REPLY_PROVIDED_EVENT,
            payload={
                "session_id": "1",
                "turn_index": 2,
                "source": {
                    "origin": "mailbox",
                    "question_id": question_id,
                },
            },
        )

        report = self._collect()
        self.assertEqual(0, report.pauses["total"])
        self.assertEqual({}, report.pauses["by_reason"])

    def test_agent_mux_failures_are_visible_without_changing_lifecycle_metrics(
        self,
    ) -> None:
        state_dir = _make_state_dir(self.state_root, self.tmp_path / "plan-delivery")
        for hours_ago, status, acknowledged, classification in (
            (3, "accepted", True, "none"),
            (2, "retryable_exhausted", False, "retryable_outcome"),
            (1, "legacy_unacknowledged", False, "legacy_binary"),
        ):
            _append_event(
                state_dir,
                created_at=_iso(self.now, hours_ago=hours_ago),
                name="agent_mux_delivery",
                payload={
                    "run_id": "run-1",
                    "final_status": status,
                    "acknowledged": acknowledged,
                    "error_classification": classification,
                },
            )

        report = self._collect()
        delivery = report.agent_mux_delivery
        self.assertEqual(3, delivery["total"])
        self.assertEqual(1, delivery["acknowledged"])
        self.assertEqual(1, delivery["failed"])
        self.assertEqual(1, delivery["legacy_unacknowledged"])
        self.assertEqual(
            {
                "accepted": 1,
                "legacy_unacknowledged": 1,
                "retryable_exhausted": 1,
            },
            delivery["by_status"],
        )
        self.assertEqual(0, report.turns["total"])
        self.assertEqual(0, report.pauses["total"])
