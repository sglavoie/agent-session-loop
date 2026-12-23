"""The surfaces a person meets every day: home, names, summaries, signals.

These pin the behavior that makes ``asl`` answer in the reader's terms: a bare
invocation is a home screen, a plan is reachable by a prefix or a title word,
a run ends on a summary and a pause on the failed check, a refusal's reason
reaches the trace, and the signals that used to fire constantly now say
something or stay quiet.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import io
import json
import os
import unittest
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    cli,
    cli_trace,
    cli_trace_notes,
    config,
    formatting,
    home,
    review_continuation,
    run_outcome_summary,
    state,
    state_plan_refs,
    state_status_text,
)
from tests.asl_everyday_surfaces_support import (
    NOW,
    TempDirCase,
    _register,
    _titled_plan,
)

ASL_TEST_PORTABLE = True


class ShorthandPlanReferenceTests(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.alpha = _titled_plan(
            self.tmp / "plans" / "aaaa11112222-333344445555",
            "Polish the reports",
            ("pending",),
        )
        self.beta = _titled_plan(
            self.tmp / "plans" / "bbbb11112222-333344445555",
            "Polish the dashboard",
            ("pending",),
        )
        _register(self.state_dir, self.alpha)
        _register(self.state_dir, self.beta)

    def _resolve(self, raw: str) -> Path:
        with contextlib.redirect_stderr(io.StringIO()) as self.stderr:
            return state_plan_refs.resolve_plan_reference(raw, self.state_dir)

    def test_a_unique_directory_prefix_resolves_and_is_announced(self) -> None:
        self.assertEqual(self.alpha, self._resolve("aaaa"))
        self.assertIn(
            "'aaaa' resolved to plan aaaa11112222-333344445555", self.stderr.getvalue()
        )
        self.assertIn("Polish the reports", self.stderr.getvalue())

    def test_a_title_fragment_resolves_case_insensitively(self) -> None:
        self.assertEqual(self.beta, self._resolve("DASHBOARD"))

    def test_an_ambiguous_shorthand_names_each_plan_by_title(self) -> None:
        with self.assertRaises(state.AmbiguousPlanError) as caught:
            self._resolve("polish")
        text = state_plan_refs.shorthand_ambiguity_text(caught.exception)
        assert text is not None
        self.assertIn("'polish' matches 2 plans", text)
        self.assertIn("aaaa11112222-333344445555  Polish the reports", text)
        self.assertIn("bbbb11112222-333344445555  Polish the dashboard", text)

    def test_an_exact_label_still_wins_without_an_announcement(self) -> None:
        self.assertEqual(self.alpha, self._resolve(self.alpha.name))
        self.assertEqual("", self.stderr.getvalue())

    def test_nothing_matching_returns_the_argument_unresolved(self) -> None:
        resolved = self._resolve("zzzz-no-such-plan")
        self.assertFalse(resolved.exists())

    def test_default_plan_dirs_are_ignored_for_a_custom_state_root(self) -> None:
        stray = _titled_plan(
            self.tmp / "data" / "agent-plans" / "cccc11112222-333344445555",
            "Unrelated work",
            ("pending",),
        )
        self.assertNotEqual(stray, self._resolve("cccc"))
        self.assertFalse(self._resolve("cccc").exists())


class HomeScreenTests(TempDirCase):
    def _home(self, *argv: str) -> tuple[int, str]:
        args = argparse.Namespace(state_dir=str(self.state_dir), json="--json" in argv)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = home.home_from_args(args, now=NOW)
        return code, out.getvalue()

    def test_an_empty_corpus_says_so_plainly(self) -> None:
        code, text = self._home()
        self.assertEqual(0, code)
        self.assertIn("Nothing needs you.", text)
        self.assertIn("Nothing is running.", text)

    def test_a_recent_finished_plan_is_listed_by_title(self) -> None:
        plan = _titled_plan(
            self.tmp / "plans" / "dddd11112222-333344445555",
            "Ship the thing",
            ("complete",),
        )
        finished = (NOW - timedelta(hours=2)).isoformat()
        _register(
            self.state_dir,
            plan,
            ok=True,
            reason="all-complete",
            run_id="r1",
            run_started_at=finished,
            run_finished_at=finished,
        )
        code, text = self._home()
        self.assertEqual(0, code)
        self.assertIn("Finished lately (1):", text)
        self.assertIn("dddd11112222  Ship the thing", text)
        self.assertIn("1/1 sessions · 2h ago", text)

    def test_json_carries_the_same_sections(self) -> None:
        code, text = self._home("--json")
        payload = json.loads(text)
        self.assertEqual(0, code)
        self.assertEqual("home", payload["command"])
        for key in (
            "running",
            "needs_you",
            "needs_you_older",
            "ready",
            "finished",
            "finished_more",
            "assurance_open",
        ):
            self.assertIn(key, payload)

    def test_a_bare_invocation_runs_the_home_command(self) -> None:
        seen: list[argparse.Namespace] = []

        def handler(args: argparse.Namespace) -> int:
            seen.append(args)
            return 0

        with mock.patch.object(cli, "resolve_handler", return_value=handler):
            self.assertEqual(0, cli.main([]))
        self.assertEqual("home", seen[0].command)

    def test_root_help_leads_with_the_everyday_commands(self) -> None:
        text = cli.build_parser(prog="asl").format_help()
        self.assertIn("everyday commands:", text)
        self.assertLess(
            text.index("everyday commands:"), text.index("supervisor-guide")
        )


class RelativeAgeTests(unittest.TestCase):
    def test_ages_are_coarse_and_never_negative(self) -> None:
        cases = {
            timedelta(seconds=5): "just now",
            timedelta(minutes=12): "12m ago",
            timedelta(hours=3, minutes=59): "3h ago",
            timedelta(days=4): "4d ago",
            timedelta(seconds=-30): "just now",
        }
        for delta, expected in cases.items():
            with self.subTest(delta=delta):
                self.assertEqual(
                    expected, formatting.format_relative_age(NOW - delta, now=NOW)
                )
        self.assertEqual("", formatting.format_relative_age(None, now=NOW))


class StatusHeadlineTests(unittest.TestCase):
    BASE: dict[str, Any] = {
        "plan_title": "Ship the thing",
        "plan_dir": "/plans/dddd11112222-333344445555",
        "sessions": [{"status": "complete"}, {"status": "pending"}],
        "next_pending": 2,
        "next_pending_id": "2",
        "runner_state": {},
    }

    def _headline(self, **fields: Any) -> list[str]:
        return state_status_text.status_headline({**self.BASE, **fields})

    def test_an_idle_plan_names_its_next_session(self) -> None:
        self.assertEqual(
            [
                "Ship the thing",
                "  1 of 2 sessions complete · not running; next is session 2",
                "  Nothing needs you.",
            ],
            self._headline(),
        )

    def test_an_active_verification_names_the_check(self) -> None:
        lines = self._headline(
            active_verification={
                "session_id": "2",
                "current_check_index": 1,
                "check_count": 3,
                "current_check_name": "e2e",
                "elapsed_seconds": 75,
            }
        )
        self.assertIn("verifying session 2 (check 2/3 e2e, 1m15s)", lines[1])
        self.assertEqual("  Nothing needs you.", lines[2])

    def test_a_pause_says_what_it_is_waiting_for(self) -> None:
        lines = self._headline(
            runner_state={
                "paused": True,
                "reason": "blocked",
                "pause_message": "the worker asked which API to keep",
                "paused_at": "2026-11-15T10:00:00+00:00",
            }
        )
        self.assertIn("paused (blocked)", lines[1])
        self.assertEqual("  Needs you: the worker asked which API to keep", lines[2])

    def test_a_quiet_turn_says_what_it_is_waiting_for(self) -> None:
        turn = {
            "session_id": "10",
            "turn_index": 9,
            "elapsed_seconds": 11400,
            "idle_seconds": 9000,
            "hang_suspected": {
                "reason": "result_received_process_alive",
                "detected_at": "2026-11-15T10:00:00+00:00",
            },
        }
        notice = {
            "run_id": "r1",
            "session_id": "10",
            "created_at": "2026-11-15T09:58:00+00:00",
            "preview": "`just accept` is running; it takes 2 to 3 hours.",
        }
        lines = self._headline(
            runner_state={"run_id": "r1"},
            active_turn=turn,
            mailbox={"latest_notice": notice},
        )
        self.assertIn("(turn 9, 3h10m00s, no output for 2h30m00s)", lines[1])
        self.assertIn("Possible hang since ", lines[2])
        self.assertIn("its reply ended but a process", lines[2])
        self.assertIn("Worker said at ", lines[3])
        self.assertIn("it takes 2 to 3 hours.", lines[3])

        # Another session's notice does not explain this turn.
        lines = self._headline(
            runner_state={"run_id": "r1"},
            active_turn={**turn, "session_id": "11", "idle_seconds": 20},
            mailbox={"latest_notice": notice},
        )
        self.assertNotIn("Worker said", "\n".join(lines))
        self.assertNotIn("no output", lines[1])

    def test_an_exhausted_review_names_the_open_finding(self) -> None:
        review_resume = {
            "blocker": "higher-cap-required",
            "source_disposition": "cycle-cap-exhausted",
            "selected_cap": 4,
            "minimum_required_cap": 5,
            "repair_groups": [{"repair_group": "a", "finding_ids": ["A-01", "A-02"]}],
        }
        for runner_state in (
            {"paused": True, "reason": "required-checks-incomplete"},
            {"run_finished_at": "x", "reason": "review-findings-unresolved"},
        ):
            with self.subTest(reason=runner_state["reason"]):
                lines = self._headline(
                    runner_state=runner_state, review_resume=review_resume
                )
                self.assertEqual(
                    "  Needs you: 2 review findings still open (A-01, A-02): "
                    "4 repair cycles used, the most this run allows; read it with "
                    "`asl review-verdict dddd11112222-333344445555`",
                    lines[2],
                )
        # Another pause keeps its own reason: the review is not what stopped it.
        lines = self._headline(
            runner_state={"paused": True, "reason": "x", "pause_message": "own reason"},
            review_resume=review_resume,
        )
        self.assertEqual("  Needs you: own reason", lines[2])

    def test_the_continue_command_raises_every_spent_budget(self) -> None:
        command = review_continuation.exhausted_review_command(
            {
                "max_repair_group_attempts": 2,
                "repair_group_attempts": {"a": 2},
                "repair_groups": [{"repair_group": "a", "finding_ids": ["A-01"]}],
                "selected_cap": 8,
                "minimum_required_cap": 9,
            },
            "/plans/one plan",
            "/state",
        )
        self.assertEqual(
            "asl run '/plans/one plan' --resume --state-dir /state "
            "--max-repair-group-attempts 3 --max-review-fix-cycles 9 "
            "--max-review-fix-cycles-ceiling 9",
            command,
        )

    def test_an_open_question_points_at_the_questions_command(self) -> None:
        lines = self._headline(waiting_for_reply={"session_id": "2"})
        self.assertIn("questions dddd11112222-333344445555", lines[2])


class RunSummaryTests(TempDirCase):
    def test_summary_names_the_plan_and_what_the_run_amounted_to(self) -> None:
        plan = _titled_plan(self.tmp / "plan", "Ship the thing", ("complete",))
        line = run_outcome_summary.summary_line(
            {
                "plan_dir": str(plan),
                "final_snapshot": {"counts": {"complete": 3, "pending": 1}},
                "duration_seconds": 754,
                "commits": [{"success": True}, {"success": True}, {"success": False}],
                "review_completed": True,
                "review_verdict": {"status_line": "Status: All clear, no findings"},
            }
        )
        self.assertEqual(
            "Summary: Ship the thing — 3 of 4 sessions complete; ran 12m34s; "
            "2 commits; review: All clear, no findings",
            line,
        )

    def test_a_failed_check_is_named_with_the_end_of_its_output(self) -> None:
        stdout = self.tmp / "check-stdout.gz"
        stdout.write_bytes(
            gzip.compress(
                b"collected 3 items\n\nFAILED test_x - assert 1 == 2\n1 failed\n"
            )
        )
        lines = run_outcome_summary.failed_check_lines(
            {
                "pause_details": {
                    "checks": [
                        {"name": "lint", "status": "pass"},
                        {
                            "name": "unit",
                            "status": "fail",
                            "detail": "command exited 1: pytest",
                            "stdout_artifact_path": str(stdout),
                            "stderr_artifact_path": str(self.tmp / "missing.gz"),
                        },
                    ]
                }
            }
        )
        self.assertEqual("Failed check unit: command exited 1: pytest", lines[0])
        self.assertIn("  out | FAILED test_x - assert 1 == 2", lines)
        self.assertIn("  out | 1 failed", lines)
        self.assertIn(f"  full out: {stdout}", lines)
        self.assertFalse(any(line.startswith("  err |") for line in lines))

    def test_a_pause_without_checks_adds_nothing(self) -> None:
        self.assertEqual(
            [], run_outcome_summary.failed_check_lines({"pause_details": {}})
        )


class TraceReasonTests(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ, {cli_trace.TRACE_ENV_VAR: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(cli_trace.ORIGIN_ENV_VAR, None)
        self.addCleanup(cli_trace_notes.reset)

    def _end_record(self, argv: list[str], handler: Any) -> dict[str, Any]:
        with mock.patch.object(cli, "resolve_handler", return_value=handler):
            cli.main(argv)
        records = cli_trace.read_corpus(config.default_state_root()).records
        return records[-1]

    def test_only_a_slug_is_accepted_as_a_reason(self) -> None:
        cli_trace_notes.reset()
        for rejected in ("Plan not found: /secret/path", "", None, "UPPER", "a b"):
            cli_trace_notes.note_reason(rejected)
            self.assertIsNone(cli_trace_notes.noted_reason(), rejected)
        cli_trace_notes.note_reason("plan-not-found")
        self.assertEqual("plan-not-found", cli_trace_notes.noted_reason())

    def test_a_failure_records_the_reason_the_command_noted(self) -> None:
        def handler(_args: argparse.Namespace) -> int:
            cli_trace_notes.note_reason("plan-not-found")
            return 1

        end = self._end_record(["tail", "/tmp/plan"], handler)
        self.assertEqual(cli_trace.OUTCOME_FAILED, end["outcome"])
        self.assertEqual("plan-not-found", end["reason"])

    def test_a_pause_is_recorded_as_paused_with_the_same_exit_code(self) -> None:
        def handler(_args: argparse.Namespace) -> int:
            cli_trace_notes.note_reason("verify-failed", paused=True)
            return 1

        end = self._end_record(["tail", "/tmp/plan"], handler)
        self.assertEqual(cli_trace.OUTCOME_PAUSED, end["outcome"])
        self.assertEqual(1, end["exit_code"])
        self.assertEqual("verify-failed", end["reason"])

    def test_a_success_records_no_reason_even_if_one_was_noted(self) -> None:
        def handler(_args: argparse.Namespace) -> int:
            cli_trace_notes.note_reason("plan-not-found")
            return 0

        end = self._end_record(["tail", "/tmp/plan"], handler)
        self.assertEqual(cli_trace.OUTCOME_OK, end["outcome"])
        self.assertIsNone(end["reason"])

    def test_a_note_does_not_leak_into_the_next_invocation(self) -> None:
        def noting(_args: argparse.Namespace) -> int:
            cli_trace_notes.note_reason("plan-not-found")
            return 1

        self._end_record(["tail", "/tmp/plan"], noting)
        end = self._end_record(["tail", "/tmp/plan"], lambda _args: 1)
        # Not the previous command's reason, and not silence either: a
        # failure that explained nothing is recorded as exactly that.
        self.assertEqual(cli_trace.REASON_UNSPECIFIED, end["reason"])


if __name__ == "__main__":
    unittest.main()
