"""CLI trace harness/origin, opt-out, durability and retention tests.

Split from tests/test_asl_cli_trace.py."""

from __future__ import annotations

import concurrent.futures
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from unittest import mock

from agent_session_loop import cli, cli_trace
from tests.asl_cli_trace_support import (
    CliTraceTestCase,
    _handler,
)

ASL_TEST_PORTABLE = True


class HarnessAndOriginTests(CliTraceTestCase):
    def test_allowlisted_origin_is_recorded_and_unknown_becomes_other(self) -> None:
        self.assertEqual(
            "autopilot",
            cli_trace.origin({cli_trace.ORIGIN_ENV_VAR: "autopilot"}),
        )
        self.assertEqual(
            cli_trace.ORIGIN_OTHER,
            cli_trace.origin({cli_trace.ORIGIN_ENV_VAR: "/opt/some/path"}),
        )
        self.assertEqual(cli_trace.ORIGIN_DIRECT, cli_trace.origin({}))

    def test_start_records_the_detected_harness_and_origin(self) -> None:
        parser = cli.build_parser(prog="asl")

        invocation = cli_trace.start(
            parser,
            ["tail", "/tmp/plan"],
            env={"CLAUDECODE": "1", cli_trace.ORIGIN_ENV_VAR: "plan-launch"},
        )
        invocation.finish(exit_code=0, outcome=cli_trace.OUTCOME_OK)

        start, _ = self.assert_pair(self.records())

        self.assertEqual("claude", start["harness"])
        self.assertEqual("plan-launch", start["origin"])

    def test_ambiguous_harness_detection_records_null(self) -> None:
        parser = cli.build_parser(prog="asl")

        cli_trace.start(
            parser, ["tail", "/tmp/plan"], env={"CLAUDECODE": "1", "CODEX_HOME": "/x"}
        )

        self.assertIsNone(self.records()[0]["harness"])

    def test_the_suite_disables_tracing_under_the_product_variable(self) -> None:
        import tests

        self.assertEqual(cli_trace.TRACE_ENV_VAR, tests.TRACE_ENV_VAR)

    def test_every_named_origin_constant_is_allowlisted(self) -> None:
        for name in (
            cli_trace.ORIGIN_DIRECT,
            cli_trace.ORIGIN_AUTOPILOT,
            cli_trace.ORIGIN_PLAN_LAUNCH,
            cli_trace.ORIGIN_INSTALL_VERIFY,
        ):
            self.assertIn(name, cli_trace.ORIGIN_NAMES)
        self.assertNotIn(cli_trace.ORIGIN_OTHER, cli_trace.ORIGIN_NAMES)

    def test_child_env_marks_the_origin_and_preserves_every_other_entry(self) -> None:
        child = cli_trace.child_env(
            {"PATH": "/bin", "HOME": "/home/x"}, cli_trace.ORIGIN_PLAN_LAUNCH
        )

        self.assertEqual("plan-launch", child[cli_trace.ORIGIN_ENV_VAR])
        self.assertEqual("/bin", child["PATH"])
        self.assertEqual("/home/x", child["HOME"])

    def test_child_env_overrides_an_inherited_or_supplied_origin(self) -> None:
        base = {cli_trace.ORIGIN_ENV_VAR: cli_trace.ORIGIN_DIRECT}

        child = cli_trace.child_env(base, cli_trace.ORIGIN_AUTOPILOT)

        self.assertEqual("autopilot", child[cli_trace.ORIGIN_ENV_VAR])
        self.assertEqual(cli_trace.ORIGIN_DIRECT, base[cli_trace.ORIGIN_ENV_VAR])

    def test_child_env_records_the_launcher_origin_end_to_end(self) -> None:
        parser = cli.build_parser(prog="asl")
        child = cli_trace.child_env(
            {cli_trace.ORIGIN_ENV_VAR: "direct", cli_trace.TRACE_ENV_VAR: "1"},
            cli_trace.ORIGIN_INSTALL_VERIFY,
        )

        cli_trace.start(parser, ["status", "/tmp/plan"], env=child)

        self.assertEqual("install-verify", self.records()[0]["origin"])


class CurrentInvocationTests(CliTraceTestCase):
    def test_the_current_id_matches_the_record_this_process_wrote(self) -> None:
        parser = cli.build_parser(prog="asl")

        invocation = cli_trace.start(parser, ["tail", "/tmp/plan"])

        self.assertEqual(invocation.invocation_id, cli_trace.current_invocation_id())
        self.assertEqual(
            self.records()[0]["invocation_id"], cli_trace.current_invocation_id()
        )

    def test_an_untraced_process_leaves_the_current_id_unchanged(self) -> None:
        parser = cli.build_parser(prog="asl")
        cli_trace.start(parser, ["tail", "/tmp/plan"])
        traced_id = cli_trace.current_invocation_id()

        with mock.patch.dict(os.environ, {cli_trace.TRACE_ENV_VAR: "0"}):
            disabled = cli_trace.start(parser, ["tail", "/tmp/plan"])

        self.assertEqual("", disabled.invocation_id)
        self.assertEqual(traced_id, cli_trace.current_invocation_id())


class OptOutTests(CliTraceTestCase):
    def test_opt_out_writes_nothing_and_preserves_the_exit_code(self) -> None:
        with mock.patch.dict(os.environ, {cli_trace.TRACE_ENV_VAR: "0"}):
            self.assertEqual(7, self.run_main(["tail", "/tmp/plan"], _handler(7)))

        self.assertFalse(self.root.exists())

    def test_opt_out_also_suppresses_help_and_usage_pairs(self) -> None:
        with (
            mock.patch.dict(os.environ, {cli_trace.TRACE_ENV_VAR: "0"}),
            redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            cli.main(["--help"])

        self.assertFalse(self.root.exists())

    def test_only_the_documented_falsy_values_disable_tracing(self) -> None:
        for value in ("0", "false", "NO", " off "):
            with self.subTest(value=value):
                self.assertFalse(cli_trace.enabled({cli_trace.TRACE_ENV_VAR: value}))
        for value in ("1", "true", "", "yes-please"):
            with self.subTest(value=value):
                self.assertTrue(cli_trace.enabled({cli_trace.TRACE_ENV_VAR: value}))
        self.assertTrue(cli_trace.enabled({}))


class DurabilityTests(CliTraceTestCase):
    def test_concurrent_writers_never_interleave_a_record(self) -> None:
        parser = cli.build_parser(prog="asl")

        def write_pair(_index: int) -> None:
            invocation = cli_trace.start(parser, ["tail", "/tmp/plan"])
            invocation.finish(exit_code=0, outcome=cli_trace.OUTCOME_OK)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(write_pair, range(24)))

        lines = self.today_file().read_text(encoding="utf-8").splitlines()

        self.assertEqual(48, len(lines))
        for line in lines:
            json.loads(line)
        self.assertEqual(
            24, len({record["invocation_id"] for record in self.records()})
        )

    def test_an_unmatched_start_stays_readable_and_does_not_block_later_records(
        self,
    ) -> None:
        parser = cli.build_parser(prog="asl")
        cli_trace.start(parser, ["tail", "/tmp/plan"])

        self.run_main(["metrics"], _handler(0))

        records = self.records()

        self.assertEqual(
            [cli_trace.EVENT_START, cli_trace.EVENT_START, cli_trace.EVENT_END],
            [record["event"] for record in records],
        )
        self.assertEqual(2, len({record["invocation_id"] for record in records}))

    def test_malformed_lines_are_skipped_and_never_rewritten(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.today_file()
        path.write_text('not json\n{"event": "start"\n[1, 2, 3]\n\n', encoding="utf-8")

        self.run_main(["tail", "/tmp/plan"], _handler(0))

        corpus = self.corpus()
        self.assertEqual(2, len(corpus.records))
        self.assertEqual(3, corpus.malformed_lines)
        self.assertTrue(path.read_text(encoding="utf-8").startswith("not json\n"))

    def test_a_write_failure_never_changes_the_command_outcome(self) -> None:
        with mock.patch.object(cli_trace, "_append", side_effect=OSError("read-only")):
            self.assertEqual(5, self.run_main(["tail", "/tmp/plan"], _handler(5)))

        self.assertEqual([], self.records())

    def test_a_classification_failure_never_changes_the_command_outcome(self) -> None:
        with mock.patch.object(cli_trace, "classify", side_effect=RuntimeError("boom")):
            self.assertEqual(0, self.run_main(["tail", "/tmp/plan"], _handler(0)))

        self.assertEqual([], self.records())

    def test_an_unreadable_trace_file_is_skipped_by_the_reader(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.today_file().write_bytes(b"\xff\xfe not utf-8\n")

        self.assertEqual([], self.records())


class RetentionTests(CliTraceTestCase):
    def test_files_older_than_the_retention_window_are_pruned(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        today = datetime.now(UTC).date()
        expired = self.root / cli_trace.trace_file_name(
            today - timedelta(days=cli_trace.RETENTION_DAYS + 1)
        )
        kept = self.root / cli_trace.trace_file_name(today - timedelta(days=1))
        unrelated = self.root / f"{cli_trace.FILE_PREFIX}not-a-date.jsonl"
        for path in (expired, kept, unrelated):
            path.write_text("", encoding="utf-8")

        self.run_main(["tail", "/tmp/plan"], _handler(0))

        self.assertFalse(expired.exists())
        self.assertTrue(kept.exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue(self.today_file().exists())


if __name__ == "__main__":
    unittest.main()
