"""Everyday-surface signals: metrics, assurance hints, reasons, roots and tails."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_session_loop import (
    assurance_cli_common,
    cli,
    cli_trace,
    cli_trace_notes,
    events,
    formatting,
    metrics_invocations,
    metrics_render,
    plans_metadata,
    preflight_environment,
    run_inputs,
    state_status_text,
    tail_event_messages,
)
from tests.asl_everyday_surfaces_support import (
    NOW,
    TempDirCase,
)
from tests.support import write_plan

ASL_TEST_PORTABLE = True


class MetricsPauseAndReasonTests(TempDirCase):
    def _write(self, rows: list[tuple[str, str, str | None]]) -> None:
        lines = []
        for index, (command, outcome, reason) in enumerate(rows):
            base = {
                "schema_version": 1,
                "invocation_id": f"id-{index}",
                "pid": 1,
                "command_path": [command],
                "options": [],
                "help_depth": None,
                "harness": "codex",
                "origin": "direct",
            }
            stamp = (NOW - timedelta(minutes=index + 1)).isoformat()
            lines.append(json.dumps({**base, "event": "start", "timestamp": stamp}))
            lines.append(
                json.dumps(
                    {
                        **base,
                        "event": "end",
                        "timestamp": stamp,
                        "exit_code": 0 if outcome == "ok" else 1,
                        "outcome": outcome,
                        "reason": reason,
                        "duration_ms": 10.0,
                        "exception_type": None,
                        "exception_site": None,
                    }
                )
            )
        path = self.state_dir / cli_trace.trace_file_name(NOW.date())
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_pauses_are_counted_apart_and_reasons_are_ranked(self) -> None:
        self._write(
            [
                ("run", "paused", "verify-failed"),
                ("run", "paused", "verify-failed"),
                ("run", "failed", "input-error"),
                ("preflight", "failed", "env-git"),
                ("preflight", "failed", "env-git"),
                ("preflight", "failed", "env-git"),
                ("status", "ok", None),
            ]
        )
        section = metrics_invocations.collect_cli_invocations(
            self.state_dir, cutoff=NOW - timedelta(days=1)
        )
        self.assertEqual(2, section["pauses"])
        self.assertEqual(4, section["nonzero_exits"])
        self.assertEqual(
            [
                {"command": "preflight", "reason": "env-git", "count": 3},
                {"command": "run", "reason": "verify-failed", "count": 2},
                {"command": "run", "reason": "input-error", "count": 1},
            ],
            section["failure_reasons"],
        )
        # A pause is the loop working as designed, so it is not a failure row.
        self.assertEqual(
            {"failed"}, {entry["outcome"] for entry in section["recent_failures"]}
        )
        self.assertEqual("env-git", section["recent_failures"][-1]["reason"])

    def test_long_durations_read_as_time_not_as_milliseconds(self) -> None:
        self.assertEqual("316 ms", metrics_render._format_duration_ms(316.4))
        self.assertEqual("9m10s", metrics_render._format_duration_ms(550_327))
        self.assertEqual("n/a", metrics_render._format_duration_ms(None))


class AssuranceNextStepTests(unittest.TestCase):
    def _row(self, issue_id: str, count: int, state: str = "open") -> dict[str, Any]:
        return {"issue_id": issue_id, "occurrence_count": count, "state": state}

    def test_the_most_seen_open_issue_is_where_to_start(self) -> None:
        lines = assurance_cli_common._next_step_lines(
            [
                self._row("ASI-1", 2),
                self._row("ASI-2", 49),
                self._row("ASI-3", 80, state="resolved"),
            ]
        )
        self.assertEqual(
            "Start with ASI-2 (seen 49 time(s)): `asl assurance show ASI-2`", lines[0]
        )
        for verb in ("resolve", "dismiss", "accept-risk"):
            self.assertIn(f"`asl assurance {verb} ASI-2`", lines[1])

    def test_a_listing_with_nothing_open_adds_no_next_step(self) -> None:
        self.assertEqual(
            [],
            assurance_cli_common._next_step_lines(
                [self._row("ASI-3", 80, state="resolved")]
            ),
        )
        self.assertEqual([], assurance_cli_common._next_step_lines([]))

    def test_an_age_is_added_only_for_a_usable_timestamp(self) -> None:
        recent = (datetime.now(UTC) - timedelta(hours=3, minutes=1)).isoformat()
        self.assertEqual(" (3h ago)", assurance_cli_common._age(recent, " ({})"))
        self.assertEqual("", assurance_cli_common._age(None, " ({})"))
        self.assertEqual("", assurance_cli_common._age("not a time", " ({})"))


class StatusLocalTimeTests(unittest.TestCase):
    def test_a_stored_utc_moment_is_printed_on_the_local_clock(self) -> None:
        stamp = "2026-06-19T12:00:00+00:00"
        expected = formatting.format_local_timestamp(datetime.fromisoformat(stamp))
        self.assertEqual(expected, state_status_text._when(stamp))
        self.assertEqual(expected, state_status_text._when("2026-06-19T12:00:00Z"))

    def test_a_missing_or_unparseable_moment_is_not_invented(self) -> None:
        self.assertEqual("unknown", state_status_text._when(None))
        self.assertEqual("none", state_status_text._when("", "none"))
        self.assertEqual("soon", state_status_text._when("soon"))


class TextModeReasonTests(TempDirCase):
    """A text-mode refusal reaches the trace with the reason JSON would give."""

    def _reason_after(self, argv: list[str]) -> str | None:
        cli_trace_notes.reset()
        self.addCleanup(cli_trace_notes.reset)
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = cli.main(argv)
        self.assertNotEqual(0, code)
        return cli_trace_notes.noted_reason()

    def test_commands_note_their_reason_without_json(self) -> None:
        missing = str(self.tmp / "no-such-plan")
        state_dir = ["--state-dir", str(self.state_dir)]
        cases = {
            "plan-not-found": [
                ["status", missing, *state_dir],
                ["tail", missing, "--no-follow", *state_dir],
                ["progress", missing],
            ],
            "input-error": [
                ["sessions", "--limit", "-1", *state_dir],
                ["plans", "--stale-days", "-1", *state_dir],
            ],
        }
        for expected, commands in cases.items():
            for argv in commands:
                with self.subTest(argv=argv[0]):
                    self.assertEqual(expected, self._reason_after(argv))


class DirtyTreeDetailTests(unittest.TestCase):
    def test_the_dirty_paths_are_named_and_the_rest_counted(self) -> None:
        porcelain = "".join(f" M src/file{index}.py\n" for index in range(7))
        self.assertEqual(
            "commit-mode: per-session; dirty: src/file0.py, src/file1.py, "
            "src/file2.py, src/file3.py, src/file4.py (+2 more)",
            preflight_environment._dirty_detail("per-session", porcelain),
        )

    def test_an_empty_status_adds_nothing(self) -> None:
        self.assertEqual(
            "commit-mode: at-end", preflight_environment._dirty_detail("at-end", "")
        )


class PreparedRootTests(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.plan = self.tmp / "plan"
        write_plan(self.plan, ("pending",))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.elsewhere = self.tmp / "elsewhere"
        self.elsewhere.mkdir()
        plans_metadata.save_plan_metadata(self.plan, self.repo)

    def _bound(self, cwd_arg: str | None, cwd: Path) -> Path | None:
        args = argparse.Namespace(cwd=cwd_arg, plan_dir=str(self.plan))
        return run_inputs._prepared_root_for_unstated_cwd(args, cwd)

    def test_an_unstated_cwd_adopts_the_prepared_root(self) -> None:
        self.assertEqual(self.repo, self._bound(None, self.elsewhere))

    def test_a_stated_cwd_is_left_for_the_binding_check_to_refuse(self) -> None:
        self.assertIsNone(self._bound(str(self.elsewhere), self.elsewhere))

    def test_explicit_dot_refuses_a_different_prepared_root(self) -> None:
        stdout = io.StringIO()
        with (
            contextlib.chdir(self.elsewhere),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = cli.main(
                [
                    "run",
                    str(self.plan),
                    "--cwd",
                    ".",
                    "--dry-run",
                    "--json",
                    "--state-dir",
                    str(self.state_dir),
                ]
            )
        self.assertEqual(1, code)
        payload = json.loads(stdout.getvalue())
        self.assertEqual("workspace-error", payload["reason"])
        self.assertEqual(str(self.elsewhere), payload["cwd"])

    def test_already_in_the_prepared_root_changes_nothing(self) -> None:
        self.assertIsNone(self._bound(None, self.repo))

    def test_an_unbound_plan_changes_nothing(self) -> None:
        other = self.tmp / "unbound"
        write_plan(other, ("pending",))
        args = argparse.Namespace(cwd=None, plan_dir=str(other))
        self.assertIsNone(
            run_inputs._prepared_root_for_unstated_cwd(args, self.elsewhere)
        )


class QuietTailTests(unittest.TestCase):
    def _record(self, name: str, **payload: Any) -> dict[str, Any]:
        return {"name": name, "payload": payload, "created_at": NOW.isoformat()}

    def test_bookkeeping_is_routine_and_work_is_not(self) -> None:
        routine = [
            self._record("finalization_heartbeat"),
            self._record("conversation_continuation"),
            self._record(events.AGENT_MUX_DELIVERY_EVENT, final_status="accepted"),
            self._record(events.AGENT_MUX_DELIVERY_EVENT, final_status="duplicate"),
        ]
        shown = [
            self._record(events.AGENT_MUX_DELIVERY_EVENT, final_status="failed"),
            self._record("turn_started"),
            self._record("run_finished"),
            self._record(events.RUN_PAUSED_EVENT),
        ]
        for record in routine:
            self.assertTrue(tail_event_messages.is_routine(record), record)
        for record in shown:
            self.assertFalse(tail_event_messages.is_routine(record), record)


if __name__ == "__main__":
    unittest.main()
