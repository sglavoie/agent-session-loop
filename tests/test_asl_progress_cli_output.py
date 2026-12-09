"""``asl progress`` output, error and follow-mode tests.

Split from tests/test_asl_progress_cli.py."""

from __future__ import annotations

from agent_session_loop import state_mailbox_status
from tests.asl_progress_cli_support import ProgressCliBase

# ruff: noqa: F403, F405
from tests.asl_progress_test_support import *

ASL_TEST_PORTABLE = True


class _FollowerStopEvent(threading.Event):
    """Expose when the follower has read the journal's initial contents."""

    def __init__(self) -> None:
        super().__init__()
        self.polling = threading.Event()

    def wait(self, timeout: float | None = None) -> bool:
        self.polling.set()
        return super().wait(timeout)


class ProgressCliOutputTests(ProgressCliBase):
    """Coverage for ``asl progress`` output and follow mode."""

    def test_progress_prints_existing_journal_to_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1",))
            self._run_backfill(plan_dir)

            code, out, err = self._run_progress(plan_dir)

            self.assertEqual(0, code, err)
            self.assertEqual("", err)
            self.assertEqual(
                plans_progress.progress_path(plan_dir).read_text(encoding="utf-8"),
                out,
            )

    def test_progress_errors_when_journal_missing_without_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))

            code, out, err = self._run_progress(plan_dir)

            self.assertEqual(1, code)
            self.assertIn("does not exist", err)
            self.assertIn("asl backfill-progress", err)

    def test_progress_json_returns_entries_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1", "2"))
            self._run_backfill(plan_dir)

            code, out, err = self._run_progress(plan_dir, json_output=True)

            self.assertEqual(0, code, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual("progress", payload["command"])
            self.assertEqual(2, payload["entry_count"])
            self.assertEqual(2, len(payload["entries"]))
            first = payload["entries"][0]
            self.assertEqual(
                {
                    "session_id",
                    "status",
                    "completed_at",
                    "files_modified",
                    "key_decisions",
                    "discovered_facts",
                    "open_questions",
                    "blockers",
                },
                set(first.keys()),
            )
            self.assertEqual("1", first["session_id"])
            self.assertEqual("complete", first["status"])
            self.assertEqual(["file-1.py"], first["files_modified"])
            self.assertEqual("decision for 1", first["key_decisions"])
            self.assertEqual(["fact about 1"], first["discovered_facts"])
            self.assertEqual(["question about 1"], first["open_questions"])

    def test_progress_json_empty_entries_when_journal_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))

            code, out, err = self._run_progress(plan_dir, json_output=True)

            self.assertEqual(0, code, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual([], payload["entries"])
            self.assertEqual(0, payload["entry_count"])

    def test_progress_fails_alike_in_both_modes_when_plan_dir_is_missing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "missing"

            code, out, err = self._run_progress(plan_dir, json_output=True)
            self.assertEqual(1, code)
            self.assertEqual("", err)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual("plan-not-found", payload["reason"])
            self.assertIn("plan directory does not exist", payload["error"])
            self.assertIn("details", payload)

            code, out, err = self._run_progress(plan_dir)
            self.assertEqual(1, code)
            self.assertEqual("", out)
            self.assertIn("plan directory does not exist", err)
            # Backfilling cannot help a directory that is not there.
            self.assertNotIn("backfill-progress", err)

    def test_progress_json_errors_on_malformed_journal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))
            plans_progress.progress_path(plan_dir).write_text(
                "# Progress Journal\n"
                "<!-- agent-session-loop progress-journal v999 -->\n",
                encoding="utf-8",
            )

            code, out, err = self._run_progress(plan_dir, json_output=True)

            self.assertEqual(1, code)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual("progress", payload["command"])
            self.assertEqual("malformed-progress-journal", payload["reason"])
            self.assertIn("v999", payload["error"])

    def test_progress_reports_a_non_utf8_journal_instead_of_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            self._write_completed_plan(plan_dir, ("1",))
            self._run_backfill(plan_dir)
            with plans_progress.progress_path(plan_dir).open("ab") as journal:
                journal.write(b"\xff\n")

            code, out, err = self._run_progress(plan_dir, json_output=True)
            self.assertEqual(1, code, err)
            payload = json.loads(out)
            self.assertEqual("malformed-progress-journal", payload["reason"])
            self.assertIn("not valid UTF-8", payload["error"])

            # The text view shows the journal as written, the byte replaced.
            code, out, err = self._run_progress(plan_dir)
            self.assertEqual(0, code, err)
            self.assertIn("## Session 1", out)
            self.assertTrue(out.endswith("�\n"))

            # `asl status` reaches its unreadable-journal branch.
            journal = state_mailbox_status._progress_journal_payload(plan_dir)
            self.assertTrue(journal["present"])
            self.assertIn("not valid UTF-8", journal["error"])

    def test_progress_refuses_tail_with_json_as_an_input_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))

            code, out, err = self._run_progress(plan_dir, tail=True, json_output=True)

            self.assertEqual(1, code)
            self.assertEqual("", err)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual("input-error", payload["reason"])
            self.assertIn("--tail", payload["error"])

    def test_follow_progress_reprints_a_journal_rewritten_shorter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            plan_dir.mkdir()
            journal = plans_progress.progress_path(plan_dir)
            journal.write_text("# Progress\n" + "old entry\n" * 20, encoding="utf-8")
            stop = _FollowerStopEvent()
            seen = threading.Event()

            class WaitableStringIO(io.StringIO):
                def write(self, value: str) -> int:
                    written = super().write(value)
                    if "appended after" in self.getvalue():
                        seen.set()
                    return written

            buffer = WaitableStringIO()
            thread = threading.Thread(
                target=progress_cli.follow_progress,
                args=(plan_dir,),
                kwargs={"out": buffer, "poll_interval": 0.01, "stop_event": stop},
                daemon=True,
            )
            thread.start()
            try:
                self.assertTrue(stop.polling.wait(timeout=2.0))
                # A forced backfill replaces the journal whole, shorter.
                replacement = journal.with_name("progress.md.tmp")
                replacement.write_text("# Progress\nrebuilt\n", encoding="utf-8")
                os.replace(replacement, journal)
                with journal.open("a", encoding="utf-8") as handle:
                    handle.write("appended after\n")
                self.assertTrue(seen.wait(timeout=2.0), buffer.getvalue())
            finally:
                stop.set()
                thread.join(timeout=2.0)

            output = buffer.getvalue()
            self.assertIn("--- progress.md rewritten ---\n", output)
            self.assertIn("rebuilt\n", output)
            self.assertNotIn("old entry", output)

    def test_follow_progress_streams_newly_appended_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            plan_dir.mkdir()
            initial_entry = plans_models.ProgressEntry(
                session_id=plans_session_ids.parse_session_id("1"),
                status="complete",
                completed_at="2026-06-19T15:00:00Z",
                files_modified=("first.py",),
                key_decisions=None,
                discovered_facts=(),
                open_questions=(),
                blockers=None,
            )
            plans_progress.append_progress_entry(plan_dir, initial_entry)

            buffer = io.StringIO()
            stop = _FollowerStopEvent()
            seen_new_entry = threading.Event()

            class WaitableStringIO(io.StringIO):
                def write(self, value: str) -> int:
                    written = super().write(value)
                    if "Session 2" in self.getvalue():
                        seen_new_entry.set()
                    return written

            buffer = WaitableStringIO()
            thread = threading.Thread(
                target=progress_cli.follow_progress,
                args=(plan_dir,),
                kwargs={
                    "out": buffer,
                    "poll_interval": 0.01,
                    "stop_event": stop,
                },
                daemon=True,
            )
            thread.start()
            try:
                self.assertTrue(stop.polling.wait(timeout=2.0))
                second_entry = plans_models.ProgressEntry(
                    session_id=plans_session_ids.parse_session_id("2"),
                    status="complete",
                    completed_at="2026-06-19T15:30:00Z",
                    files_modified=("second.py",),
                    key_decisions="kept inline",
                    discovered_facts=(),
                    open_questions=(),
                    blockers=None,
                )
                plans_progress.append_progress_entry(plan_dir, second_entry)
                self.assertTrue(
                    seen_new_entry.wait(timeout=2.0),
                    "follow_progress did not pick up the new entry in time",
                )
            finally:
                stop.set()
                thread.join(timeout=2.0)
                self.assertFalse(thread.is_alive())

            output = buffer.getvalue()
            self.assertIn("## Session 2 — complete", output)
            self.assertIn("- Files touched: second.py", output)
            # The pre-existing Session 1 entry was already in the file when
            # the follower started, so it should not appear in the streamed
            # output.
            self.assertNotIn("## Session 1 — complete", output)
