"""Workflow metrics: assurance section and undecodable records.

Split from tests/test_asl_metrics_collection.py."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from agent_session_loop import assurance_projection as assurance_projection
from agent_session_loop import (
    metrics,
    metrics_models,
)
from tests.asl_metrics_support import (
    _iso,
    _publish_audit,
)

ASL_TEST_PORTABLE = True


class AssuranceMetricsSectionTests(unittest.TestCase):
    """The assurance section is aggregated once from the corpus-wide ledger."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.state_root = self.tmp_path / "state"
        self.state_root.mkdir()
        self.now = datetime.now(UTC)

    def _collect(self) -> metrics.MetricsReport:
        return metrics.collect_metrics(
            state_dir=self.state_root, since_days=7, now=self.now
        )

    def test_absent_ledger_reports_an_empty_but_available_section(self) -> None:
        report = self._collect()
        self.assertTrue(report.assurance["available"])
        self.assertEqual(report.assurance["runs_recorded"], 0)
        self.assertEqual(report.assurance["issues"]["open_total"], 0)
        self.assertIn("assurance", report.to_dict())

    def test_section_reports_coverage_findings_and_dispositions(self) -> None:
        _publish_audit(self.state_root, recorded_at=_iso(self.now, hours_ago=3))
        assurance_projection.record_disposition(
            "ASI-1",
            "dismiss",
            state_dir=self.state_root,
            recorded_at=_iso(self.now, hours_ago=1),
        )

        section = self._collect().assurance

        self.assertEqual(section["runs_recorded"], 1)
        self.assertEqual(section["coverage"]["coverage_rate"], 1.0)
        self.assertEqual(section["audit_states"]["findings"], 1)
        self.assertEqual(section["issues"]["new"], 1)
        self.assertEqual(section["issues"]["by_severity"], {"high": 1})
        self.assertEqual(section["issues"]["by_category"], {"lifecycle": 1})
        self.assertEqual(section["issues"]["open_total"], 0)
        self.assertEqual(section["dispositions"]["dismissal_rate"], 1.0)
        self.assertEqual(section["dispositions"]["time_to_disposition"]["count"], 1)

    def test_records_outside_the_window_are_not_counted(self) -> None:
        _publish_audit(self.state_root, recorded_at=_iso(self.now, hours_ago=24 * 30))

        section = self._collect().assurance

        self.assertEqual(section["runs_recorded"], 0)
        self.assertEqual(section["issues"]["observations"], 0)
        self.assertEqual(section["issues"]["open_total"], 1)


class UndecodableRecordTests(unittest.TestCase):
    # Bytes that are not UTF-8 used to escape as UnicodeDecodeError and end the
    # whole metrics scan instead of reading like any other corrupt record.

    def test_a_non_utf8_event_line_is_skipped_and_its_neighbors_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_bytes(b'{"name": "a"}\n{"name": "\xff\n{"name": "b"}\n')

            records = metrics_models._read_event_records(path)

        self.assertEqual(["a", "b"], [record["name"] for record in records])

    def test_a_non_utf8_result_payload_reads_as_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.json"
            path.write_bytes(b'{"status": "\xff\xfe"}')

            self.assertIsNone(metrics_models._read_result_payload(path))


if __name__ == "__main__":
    unittest.main()
