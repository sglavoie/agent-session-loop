"""Pending audit catch-up of runs that ended without an audit."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    assurance_catchup,
    assurance_catchup_support,
    assurance_ledger,
    assurance_projection,
    events,
    state,
    state_abandonment,
    state_assurance_pending,
)
from tests.support import (
    read_jsonl,
)
from tests.support_asl_assurance_lifecycle import (
    RUN_ID,
    _ScriptedAuditor,
)
from tests.support_asl_assurance_lifecycle_catchup import PendingAuditCatchupCase


class PendingAuditCatchupTests(PendingAuditCatchupCase):
    """A run whose process died still gets audited, later and out of band."""

    def test_an_abandoned_run_is_audited_after_the_fact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history)

            report = self._process(history)

            self.assertEqual(1, report.candidate_count)
            result = report.results[0]
            self.assertEqual(assurance_catchup.OUTCOME_AUDITED, result.outcome)
            self.assertEqual("all-clear", result.state, result.reason)
            view = assurance_ledger.read_ledger(state_dir=root)
            self.assertEqual(
                [assurance_ledger.KIND_AUDIT_COMPLETED],
                [record.kind for record in view.records],
            )

    def test_the_abandoned_outcome_survives_the_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            state_path = history[2] / events.STATE_FILE_NAME
            self._abandon(history)
            before = json.loads(state_path.read_text(encoding="utf-8"))

            self._process(history)

            after = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state_abandonment.ABANDONED_REASON, after["reason"])
            self.assertEqual(before, after)
            records = read_jsonl(history[2] / events.EVENTS_FILE_NAME)
            self.assertEqual(
                events.RUN_OUTCOME_ABANDONED, records[-1]["payload"]["outcome"]
            )

    def test_processing_twice_publishes_one_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history)
            self._process(history)

            repeat = self._process(history)

            self.assertEqual(
                assurance_catchup.OUTCOME_ALREADY_AUDITED,
                repeat.results[0].outcome,
            )
            view = assurance_ledger.read_ledger(state_dir=root)
            self.assertEqual(1, len(view.records))

    def test_a_run_another_pass_holds_is_reported_rather_than_waited_on(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            run_dir = history[3]
            self._abandon(history)

            with assurance_catchup_support.claim(run_dir) as held:
                self.assertTrue(held)
                report = self._process(history)

            self.assertEqual(
                assurance_catchup.OUTCOME_CLAIMED, report.results[0].outcome
            )
            self.assertEqual((), report.audited)

    def test_a_run_that_predates_auditing_is_reported_never_audited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history, assurance=None)

            report = self._process(history)

            result = report.results[0]
            self.assertEqual(assurance_catchup.OUTCOME_SKIPPED, result.outcome)
            self.assertEqual(
                state_assurance_pending.ASSURANCE_SKIP_PREDATES, result.reason
            )
            self.assertEqual(
                0, len(assurance_ledger.read_ledger(state_dir=root).records)
            )

    def test_naming_the_run_overrides_its_recorded_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._abandon(history, assurance=None)

            report = self._process(history, run_id=RUN_ID)

            self.assertEqual(
                assurance_catchup.OUTCOME_AUDITED, report.results[0].outcome
            )

    def _publish_unavailable(self, history: tuple[Path, Path, Path, Path]) -> None:
        self._abandon(history)
        first = self._process(history, _ScriptedAuditor("not json", "still not"))
        self.assertEqual("unavailable", first.results[0].state)

    def test_naming_a_run_whose_only_audit_was_unavailable_audits_it_again(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._publish_unavailable(history)
            auditor = self._auditor(history)

            report = self._process(history, auditor, run_id=RUN_ID)

            result = report.results[0]
            self.assertEqual(assurance_catchup.OUTCOME_AUDITED, result.outcome)
            self.assertEqual("all-clear", result.state, result.reason)
            self.assertEqual(1, len(auditor.prompts))
            self.assertTrue(result.archived_artifacts)
            view = assurance_projection.read_projection(state_dir=root)
            run = view.run(RUN_ID)
            assert run is not None
            self.assertEqual(
                ["unavailable", "all-clear"],
                [summary.state for summary in run.summaries],
            )

    def test_a_bulk_pass_leaves_an_unavailable_run_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._publish_unavailable(history)
            auditor = self._auditor(history)

            report = self._process(history, auditor)

            self.assertEqual(
                assurance_catchup.OUTCOME_ALREADY_AUDITED, report.results[0].outcome
            )
            self.assertEqual([], auditor.prompts)

    def test_naming_a_run_with_a_verdict_does_not_audit_it_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._abandon(history)
            self._process(history)
            auditor = self._auditor(history)

            report = self._process(history, auditor, run_id=RUN_ID)

            self.assertEqual(
                assurance_catchup.OUTCOME_ALREADY_AUDITED, report.results[0].outcome
            )
            self.assertEqual([], auditor.prompts)


class PendingRecordReadTests(unittest.TestCase):
    """A damaged pending-audit record reads as absent rather than crashing."""

    def _record(self, root: Path, run_id: str, body: bytes) -> Path:
        plan_dir = root / "plan"
        plan_dir.mkdir(exist_ok=True)
        run_dir = state.plan_state_dir(plan_dir, root / "state") / "runs" / run_id
        run_dir.mkdir(parents=True)
        assurance_catchup.record_path(run_dir).write_bytes(body)
        return run_dir

    def test_a_record_that_is_not_utf8_reads_as_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = self._record(
                Path(tmp), "r1", b'{"run_id": "r1", "trigger": "\xff"}'
            )

            self.assertIsNone(assurance_catchup.read_pending_run(run_dir))

    def test_an_over_deep_record_reads_as_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = self._record(Path(tmp), "r1", b"[" * 1_000_000 + b"]" * 1_000_000)

            self.assertIsNone(assurance_catchup.read_pending_run(run_dir))

    def test_an_over_deep_plan_state_no_longer_describes_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = self._record(Path(tmp), "r1", b'{"run_id": "r1"}')
            pending = assurance_catchup.read_pending_run(run_dir)
            assert pending is not None
            (pending.state_dir / events.STATE_FILE_NAME).write_bytes(
                b"[" * 1_000_000 + b"]" * 1_000_000
            )

            self.assertFalse(assurance_catchup._state_still_describes(pending))

    def test_a_non_string_stamp_is_undated_and_still_sorts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._record(Path(tmp), "r1", b'{"run_id": "r1", "recorded_at": 5}')
            self._record(
                Path(tmp),
                "r2",
                b'{"run_id": "r2", "recorded_at": "2026-08-10T10:11:12+00:00"}',
            )

            pending = assurance_catchup.iter_pending_runs(state_dir=Path(tmp) / "state")

            self.assertEqual(["r1", "r2"], [item.run_id for item in pending])
            self.assertIsNone(pending[0].recorded_at)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
