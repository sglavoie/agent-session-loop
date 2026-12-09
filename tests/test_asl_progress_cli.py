# ruff: noqa: F403, F405, I001
"""Progress CLI and backfill tests."""

from __future__ import annotations

# ruff: noqa: F403, F405
from tests.asl_progress_test_support import *

from tests.asl_progress_cli_support import ProgressCliBase


ASL_TEST_PORTABLE = True


class ProgressCliTests(ProgressCliBase):
    """Coverage for ``asl backfill-progress`` and ``asl progress``."""

    def test_backfill_writes_entries_in_dotted_numeric_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            # Intentionally write filenames in non-sorted alphabetical order
            # to confirm the backfill uses snapshot order (dotted numeric).
            self._write_completed_plan(plan_dir, ("1", "1.1", "2", "10"))

            code, out, err = self._run_backfill(plan_dir)

            self.assertEqual(0, code, err)
            self.assertEqual("", err)
            self.assertIn("wrote 4 entries", out)

            entries = plans_progress.read_progress_entries(plan_dir)
            self.assertEqual(
                ["1", "1.1", "2", "10"],
                [entry.session_id.value for entry in entries],
            )
            for entry in entries:
                self.assertEqual("complete", entry.status)
                self.assertEqual(
                    (f"file-{entry.session_id.value}.py",),
                    entry.files_modified,
                )
                self.assertEqual(
                    f"decision for {entry.session_id.value}",
                    entry.key_decisions,
                )
                self.assertEqual(
                    (f"fact about {entry.session_id.value}",),
                    entry.discovered_facts,
                )
                self.assertEqual(
                    (f"question about {entry.session_id.value}",),
                    entry.open_questions,
                )

    def test_backfill_refuses_to_overwrite_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1",))
            progress_file = plans_progress.progress_path(plan_dir)
            progress_file.write_text("preexisting\n", encoding="utf-8")

            code, out, err = self._run_backfill(plan_dir)

            self.assertEqual(1, code)
            self.assertIn("already exists", err)
            self.assertIn("--force", err)
            self.assertEqual(
                "preexisting\n",
                progress_file.read_text(encoding="utf-8"),
            )

    def test_backfill_counts_a_single_entry_in_the_singular(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1",))

            code, out, err = self._run_backfill(plan_dir)

            self.assertEqual(0, code, err)
            self.assertIn("wrote 1 entry to ", out)

    def test_backfill_force_overwrites_existing_journal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1", "2"))
            progress_file = plans_progress.progress_path(plan_dir)
            progress_file.write_text(
                "stale and definitely not v1 schema\n", encoding="utf-8"
            )

            code, out, err = self._run_backfill(plan_dir, force=True)

            self.assertEqual(0, code, err)
            entries = plans_progress.read_progress_entries(plan_dir)
            self.assertEqual(2, len(entries))

    def test_backfill_force_preserves_existing_journal_when_replace_fails(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1", "2"))
            progress_file = plans_progress.progress_path(plan_dir)
            progress_file.write_text("old journal contents\n", encoding="utf-8")

            with mock.patch(
                "agent_session_loop.durability.os.replace",
                side_effect=OSError("replace failed"),
            ):
                code, out, err = self._run_backfill(plan_dir, force=True)

            self.assertEqual(1, code)
            self.assertEqual("", out)
            self.assertIn("replace failed", err)
            self.assertEqual(
                "old journal contents\n",
                progress_file.read_text(encoding="utf-8"),
            )
            self.assertEqual([], list(plan_dir.glob(".progress.md.*")))

    def test_backfill_dry_run_prints_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1", "2"))

            code, out, err = self._run_backfill(plan_dir, dry_run=True)

            self.assertEqual(0, code, err)
            self.assertEqual("", err)
            self.assertIn(plans_progress.PROGRESS_SCHEMA_COMMENT, out)
            self.assertIn("## Session 1 — complete", out)
            self.assertIn("## Session 2 — complete", out)
            self.assertFalse(plans_progress.progress_path(plan_dir).exists())

    def test_backfill_json_reports_each_outcome(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1", "2"))
            progress_file = plans_progress.progress_path(plan_dir)

            code, out, err = self._run_backfill(plan_dir, dry_run=True, as_json=True)
            self.assertEqual((0, ""), (code, err))
            preview = json.loads(out)
            self.assertEqual("dry-run", preview["reason"])
            self.assertEqual(["1", "2"], [e["session_id"] for e in preview["entries"]])
            self.assertIn("1", preview["journal"])
            self.assertFalse(progress_file.exists())

            code, out, err = self._run_backfill(plan_dir, as_json=True)
            self.assertEqual((0, ""), (code, err))
            written = json.loads(out)
            self.assertEqual("written", written["reason"])
            self.assertEqual(2, written["entries_written"])
            self.assertEqual(str(progress_file), written["progress_path"])

            code, out, err = self._run_backfill(plan_dir, as_json=True)
            self.assertEqual((1, ""), (code, err))
            self.assertEqual("progress-exists", json.loads(out)["reason"])

    def test_backfill_with_no_completed_sessions_writes_header_only(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending", "pending"))

            with mock.patch(
                "agent_session_loop.durability.os.replace",
                wraps=os.replace,
            ) as replace:
                code, out, err = self._run_backfill(plan_dir)

            self.assertEqual(0, code, err)
            self.assertEqual(1, replace.call_count)
            self.assertIn("wrote 0 entries", out)
            journal = plans_progress.progress_path(plan_dir).read_text(encoding="utf-8")
            self.assertEqual(plans_progress.PROGRESS_HEADER, journal)
            self.assertEqual((), plans_progress.read_progress_entries(plan_dir))

    def test_backfill_progress_cli_registered_in_parser(self) -> None:
        parser = cli.build_parser()
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1",))
            args = parser.parse_args(["backfill-progress", str(plan_dir)])
            self.assertEqual(
                progress_cli.backfill_progress_from_args,
                cli.resolve_handler(args),
            )
            self.assertEqual(str(plan_dir), args.plan_dir)
            self.assertFalse(args.force)
            self.assertFalse(args.dry_run)

    def test_progress_cli_registered_in_parser(self) -> None:
        parser = cli.build_parser()
        args = parser.parse_args(["progress", "/tmp/example", "--tail", "--json"])
        self.assertEqual(progress_cli.progress_from_args, cli.resolve_handler(args))
        self.assertEqual("/tmp/example", args.plan_dir)
        self.assertTrue(args.tail)
        self.assertTrue(args.json)
