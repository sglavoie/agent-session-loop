"""Pending audit catch-up ordering around recorded fixes."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from agent_session_loop import (
    assurance_catchup,
    assurance_catchup_support,
    assurance_ledger,
    assurance_models_findings,
    assurance_models_inbox,
    assurance_models_vocab,
    assurance_projection,
    events,
)
from tests.support_asl_assurance_lifecycle import (
    AFTER_FIX_TIMESTAMP,
    BEFORE_FIX_TIMESTAMP,
    FIX_TIMESTAMP,
    RUN_ID,
    SEED_RUN_ID,
    SEED_TIMESTAMP,
)
from tests.support_asl_assurance_lifecycle_catchup import PendingAuditCatchupCase


class PendingAuditGenerationTests(PendingAuditCatchupCase):
    """Audit eligibility around the newest recorded fix."""

    def _dispose(self, root: Path, kind: str, recorded_at: str) -> None:
        """Put one disposed issue in the ledger, decided at ``recorded_at``.

        Published under a run of its own so that seeding a generation boundary
        never doubles as the audit the run under test still owes.
        """
        assurance_projection.publish_audit(
            assurance_projection.AuditPublication(
                run_id=SEED_RUN_ID,
                state="findings",
                eligible=True,
                findings=(
                    assurance_models_findings.Finding(
                        category="lifecycle",
                        component="agent_session_loop/runner.py",
                        invariant_key="retry.budget-respected",
                        lane="lifecycle-retry-resume",
                        severity="high",
                        summary="A retry ran after the budget was exhausted.",
                        recommendation="Clamp the retry counter before relaunching.",
                        evidence=("events.jsonl",),
                    ),
                ),
                artifacts=(
                    assurance_models_findings.EvidenceRef(
                        kind="artifact",
                        locator="supervisor-audit-input.json",
                        digest="a" * 64,
                    ),
                ),
                completed_at=SEED_TIMESTAMP,
            ),
            state_dir=root,
            recorded_at=SEED_TIMESTAMP,
        )
        assurance_ledger.append_record(
            assurance_ledger.KIND_ISSUE_DISPOSITION,
            assurance_models_inbox.Disposition(
                issue_id="ASI-1", kind=kind, recorded_at=recorded_at
            ),
            state_dir=root,
        )

    def _date_record(
        self,
        history: tuple[Path, Path, Path, Path],
        when: str,
        *,
        started: str | None = None,
    ) -> None:
        """Date the pending record, which is otherwise stamped as the run dies.

        ``started`` defaults to ``when``: the run started and was found dead
        in the same generation.
        """
        path = assurance_catchup.record_path(history[3])
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["recorded_at"] = when
        payload["run_started_at"] = started or when
        path.write_text(json.dumps(payload), encoding="utf-8")

    def test_a_run_older_than_the_newest_fix_is_left_to_the_backlog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history)
            self._date_record(history, BEFORE_FIX_TIMESTAMP)
            self._dispose(root, "resolve", FIX_TIMESTAMP)

            report = self._process(history)

            result = report.results[0]
            self.assertEqual(assurance_catchup.OUTCOME_SKIPPED, result.outcome)
            self.assertEqual(
                assurance_catchup.REASON_SUPERSEDED_GENERATION, result.reason
            )
            inbox = assurance_projection.read_projection(state_dir=root)
            self.assertIsNone(inbox.run(RUN_ID))

    def test_a_run_found_dead_after_the_fix_is_dated_by_its_start(self) -> None:
        """Detection can come long after the fix; the run's start dates it."""
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history)
            self._date_record(
                history, AFTER_FIX_TIMESTAMP, started=BEFORE_FIX_TIMESTAMP
            )
            self._dispose(root, "resolve", FIX_TIMESTAMP)

            report = self._process(history)

            self.assertEqual(
                assurance_catchup.REASON_SUPERSEDED_GENERATION,
                report.results[0].reason,
            )

    def test_a_record_without_a_start_is_dated_by_its_detection(self) -> None:
        """A record written before the start was carried keeps its old dating."""
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history)
            path = assurance_catchup.record_path(history[3])
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload.pop("run_started_at")
            payload["recorded_at"] = BEFORE_FIX_TIMESTAMP
            path.write_text(json.dumps(payload), encoding="utf-8")
            self._dispose(root, "resolve", FIX_TIMESTAMP)

            report = self._process(history)

            self.assertEqual(
                assurance_catchup.REASON_SUPERSEDED_GENERATION,
                report.results[0].reason,
            )

    def test_naming_a_superseded_run_audits_it_anyway(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history)
            self._date_record(history, BEFORE_FIX_TIMESTAMP)
            self._dispose(root, "resolve", FIX_TIMESTAMP)

            report = self._process(history, run_id=RUN_ID)

            self.assertEqual(
                assurance_catchup.OUTCOME_AUDITED, report.results[0].outcome
            )

    def test_a_run_newer_than_the_fix_is_still_audited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history)
            self._date_record(history, AFTER_FIX_TIMESTAMP)
            self._dispose(root, "resolve", FIX_TIMESTAMP)

            report = self._process(history)

            self.assertEqual(
                assurance_catchup.OUTCOME_AUDITED, report.results[0].outcome
            )

    def test_a_dismissal_does_not_start_a_new_generation(self) -> None:
        """Dismissing a defect leaves the code exactly as the audits found it."""
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history)
            self._date_record(history, BEFORE_FIX_TIMESTAMP)
            self._dispose(root, "dismiss", FIX_TIMESTAMP)

            report = self._process(history)

            self.assertEqual(
                assurance_catchup.OUTCOME_AUDITED, report.results[0].outcome
            )

    def test_a_ledger_that_resolved_nothing_leaves_every_run_current(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._abandon(history)
            self._date_record(history, BEFORE_FIX_TIMESTAMP)

            report = self._process(history)

            self.assertEqual(
                assurance_catchup.OUTCOME_AUDITED, report.results[0].outcome
            )

    def test_an_undated_record_is_not_dropped_as_old(self) -> None:
        """A run that cannot be placed in a generation stays in the current one."""
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            self._abandon(history)
            path = assurance_catchup.record_path(history[3])
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload.pop("recorded_at")
            payload.pop("run_started_at")
            path.write_text(json.dumps(payload), encoding="utf-8")
            self._dispose(root, "resolve", FIX_TIMESTAMP)

            report = self._process(history)

            self.assertEqual(
                assurance_catchup.OUTCOME_AUDITED, report.results[0].outcome
            )

    def test_a_run_with_no_recorded_debt_is_refused_rather_than_invented(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))

            with self.assertRaises(assurance_catchup.CatchupError) as raised:
                self._process(history, run_id=RUN_ID)

            self.assertEqual(
                assurance_catchup.REASON_UNKNOWN_RUN, raised.exception.reason
            )

    def test_a_later_run_supersedes_the_evidence_and_stops_the_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            state_path = history[2] / events.STATE_FILE_NAME
            self._abandon(history)
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            payload["run_id"] = "20260811T000000000000Z-9999"
            state_path.write_text(json.dumps(payload), encoding="utf-8")

            report = self._process(history)

            result = report.results[0]
            self.assertEqual(assurance_catchup.OUTCOME_UNUSABLE, result.outcome)
            self.assertEqual(
                assurance_catchup.REASON_EVIDENCE_SUPERSEDED, result.reason
            )

    def test_the_limit_bounds_the_audits_a_pass_launches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._abandon(history)

            report = self._process(history, limit=1)

            self.assertEqual(1, len(report.audited))
            self.assertFalse(report.limit_reached)
            with self.assertRaises(assurance_catchup.CatchupError):
                self._process(history, limit=0)

    def test_a_run_that_died_mid_audit_is_re_audited_beside_its_leftovers(self) -> None:
        attempt_dir_name = f"{assurance_models_vocab.ATTEMPT_DIR_PREFIX}1"
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            root = history[2].parent
            run_dir = history[3]
            self._abandon(history)
            # What a runner killed after its own audit began leaves behind. The
            # canonical writers create exclusively, so without archiving these
            # the re-audit refuses and reports a no-op as a completed audit.
            (run_dir / assurance_models_vocab.AUDIT_INPUT_FILENAME).write_text(
                "{}", encoding="utf-8"
            )
            (run_dir / attempt_dir_name).mkdir()

            report = self._process(history)

            result = report.results[0]
            self.assertEqual(assurance_catchup.OUTCOME_AUDITED, result.outcome)
            self.assertEqual("all-clear", result.state, result.reason)
            self.assertEqual(
                [assurance_models_vocab.AUDIT_INPUT_FILENAME, attempt_dir_name],
                list(result.archived_artifacts),
            )
            archive = (
                run_dir / f"{assurance_catchup_support.ABANDONED_AUDIT_ARCHIVE_PREFIX}1"
            )
            self.assertEqual(
                "{}",
                (archive / assurance_models_vocab.AUDIT_INPUT_FILENAME).read_text(
                    encoding="utf-8"
                ),
            )
            self.assertTrue((archive / attempt_dir_name).is_dir())
            self.assertTrue(
                (run_dir / assurance_models_vocab.AUDIT_REPORT_FILENAME).is_file()
            )
            view = assurance_ledger.read_ledger(state_dir=root)
            self.assertEqual(
                [assurance_ledger.KIND_AUDIT_COMPLETED],
                [record.kind for record in view.records],
            )

    def test_an_override_replaces_the_dead_run_s_own_audit_harness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._abandon(history, run_config={"audit_harness": "codex"})
            auditor = self._auditor(history)

            report = self._process(
                history,
                auditor,
                overrides=assurance_catchup.AuditOverrides(harness="claude"),
            )

            self.assertEqual(
                assurance_catchup.OUTCOME_AUDITED, report.results[0].outcome
            )
            self.assertEqual("claude", auditor.harnesses[0])
