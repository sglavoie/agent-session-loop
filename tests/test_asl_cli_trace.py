"""Privacy-safe CLI invocation trace tests.

Tracing is disabled package-wide in ``tests/__init__.py``; every case here
re-enables it inside a temporary XDG state root so no test can touch the
developer's live traces.
"""

from __future__ import annotations

import argparse
import io
import os
import stat
from contextlib import redirect_stderr, redirect_stdout

from agent_session_loop import cli, cli_trace
from tests.asl_cli_trace_support import (
    CliTraceTestCase,
    _handler,
)

ASL_TEST_PORTABLE = True


class SuccessfulInvocationTests(CliTraceTestCase):
    def test_successful_invocation_writes_a_start_and_end_pair(self) -> None:
        self.assertEqual(0, self.run_main(["tail", "/tmp/plan"], _handler(0)))

        start, end = self.assert_pair(self.records())

        self.assertEqual(cli_trace.SCHEMA_VERSION, start["schema_version"])
        self.assertEqual(os.getpid(), start["pid"])
        self.assertEqual(["tail"], start["command_path"])
        self.assertEqual([], start["options"])
        self.assertIsNone(start["help_depth"])
        self.assertEqual(cli_trace.ORIGIN_DIRECT, start["origin"])
        self.assertEqual(0, end["exit_code"])
        self.assertEqual(cli_trace.OUTCOME_OK, end["outcome"])
        self.assertIsNone(end["exception_type"])
        self.assertGreaterEqual(end["duration_ms"], 0.0)

    def test_recognized_option_names_are_recorded_without_their_values(self) -> None:
        self.run_main(
            ["tail", "/tmp/plan", "--no-follow", "--lines", "42"], _handler(0)
        )

        start, _ = self.assert_pair(self.records())

        self.assertEqual(["--lines", "--no-follow"], start["options"])

    def test_nested_command_path_records_every_recognized_level(self) -> None:
        self.run_main(["bridge", "serve", "--plan-root", "/tmp/plans"], _handler(0))

        start, _ = self.assert_pair(self.records())

        self.assertEqual(["bridge", "serve"], start["command_path"])
        self.assertEqual(["--plan-root"], start["options"])

    def test_trace_file_is_daily_and_owner_only(self) -> None:
        self.run_main(["tail", "/tmp/plan"], _handler(0))

        path = self.today_file()

        self.assertTrue(path.is_file())
        self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode))

    def test_successful_parse_traces_under_its_effective_state_dir(self) -> None:
        override = self.tmp_path / "override"

        self.run_main(["tail", "/tmp/plan", "--state-dir", str(override)], _handler(0))

        self.assertEqual([], self.records())
        start, _ = self.assert_pair(self.records(override))
        self.assertEqual(["tail"], start["command_path"])


class FailureOutcomeTests(CliTraceTestCase):
    def test_handler_failure_records_a_failed_outcome(self) -> None:
        self.assertEqual(3, self.run_main(["tail", "/tmp/plan"], _handler(3)))

        _, end = self.assert_pair(self.records())

        self.assertEqual(3, end["exit_code"])
        self.assertEqual(cli_trace.OUTCOME_FAILED, end["outcome"])

    def test_usage_failure_records_a_pair_under_the_default_state_root(self) -> None:
        override = self.tmp_path / "override"

        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            cli.main(["tail", "/tmp/plan", "--state-dir", str(override), "--bogus"])

        self.assertEqual(2, raised.exception.code)
        # Parsing died before a namespace existed, so there is no effective
        # `--state-dir` to honor.
        self.assertEqual([], self.records(override))
        start, end = self.assert_pair(self.records())
        self.assertEqual(["tail"], start["command_path"])
        self.assertEqual(cli_trace.OUTCOME_USAGE, end["outcome"])
        self.assertEqual(2, end["exit_code"])
        self.assertIsNone(start["help_depth"])

    def test_interrupted_invocation_records_the_interrupted_exit(self) -> None:
        def interrupted(_args: argparse.Namespace) -> int:
            raise KeyboardInterrupt

        self.assertEqual(130, self.run_main(["tail", "/tmp/plan"], interrupted))

        _, end = self.assert_pair(self.records())

        self.assertEqual(130, end["exit_code"])
        self.assertEqual(cli_trace.OUTCOME_INTERRUPTED, end["outcome"])
        self.assertIsNone(end["exception_type"])

    def test_exception_records_only_the_class_name(self) -> None:
        def exploding(_args: argparse.Namespace) -> int:
            raise RuntimeError("token sk-live-should-never-be-traced")

        with self.assertRaises(RuntimeError):
            self.run_main(["tail", "/tmp/plan"], exploding)

        _, end = self.assert_pair(self.records())

        self.assertEqual("RuntimeError", end["exception_type"])
        self.assertEqual(cli_trace.OUTCOME_EXCEPTION, end["outcome"])
        self.assertIsNone(end["exit_code"])
        self.assertNotIn("sk-live", self.today_file().read_text(encoding="utf-8"))

    def test_exception_records_the_innermost_asl_site_without_its_message(
        self,
    ) -> None:
        # ASI-169: the trace kept `NameError` and nothing else, so the line to
        # open had to be dug out of a harness transcript.
        from agent_session_loop import plans_snapshot

        missing = self.tmp_path / "secret-missing-plan"

        def failing(_args: argparse.Namespace) -> int:
            plans_snapshot.require_plan_directory(missing)
            return 0

        with self.assertRaises(plans_snapshot.PlanError):
            self.run_main(["tail", "/tmp/plan"], failing)

        _, end = self.assert_pair(self.records())
        site = end["exception_site"]
        self.assertRegex(site, r"^plans_snapshot\.require_plan_directory:\d+$")
        self.assertNotIn("secret-missing-plan", self.today_file().read_text())

    def test_exception_site_is_null_without_an_exception(self) -> None:
        self.run_main(["tail", "/tmp/plan"], _handler(0))

        _, end = self.assert_pair(self.records())

        self.assertIsNone(end["exception_site"])

    def test_handler_system_exit_is_traced_and_still_propagates(self) -> None:
        def exiting(_args: argparse.Namespace) -> int:
            raise SystemExit(4)

        with self.assertRaises(SystemExit) as raised:
            self.run_main(["tail", "/tmp/plan"], exiting)

        self.assertEqual(4, raised.exception.code)
        _, end = self.assert_pair(self.records())
        self.assertEqual(4, end["exit_code"])
        self.assertEqual(cli_trace.OUTCOME_FAILED, end["outcome"])


class HelpDepthTests(CliTraceTestCase):
    def _help_records(self, argv: list[str]) -> tuple[dict, dict]:
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as raised:
            cli.main(argv)
        self.assertEqual(0, raised.exception.code)
        return self.assert_pair(self.records())

    def test_root_help_depth(self) -> None:
        start, end = self._help_records(["--help"])

        self.assertEqual(cli_trace.HELP_ROOT, start["help_depth"])
        self.assertEqual([], start["command_path"])
        self.assertEqual(cli_trace.OUTCOME_HELP, end["outcome"])
        self.assertEqual(0, end["exit_code"])

    def test_group_help_depth(self) -> None:
        start, _ = self._help_records(["bridge", "--help"])

        self.assertEqual(cli_trace.HELP_GROUP, start["help_depth"])
        self.assertEqual(["bridge"], start["command_path"])

    def test_leaf_help_depth(self) -> None:
        start, _ = self._help_records(["tail", "--help"])

        self.assertEqual(cli_trace.HELP_LEAF, start["help_depth"])
        self.assertEqual(["tail"], start["command_path"])


class RedactionTests(CliTraceTestCase):
    def test_no_value_path_or_unknown_token_reaches_the_trace(self) -> None:
        secret_root = self.tmp_path / "s3cret-state"

        self.run_main(
            ["tail", "/Users/someone/secret-plan", "--state-dir", str(secret_root)],
            _handler(0),
        )
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["tail", "/Users/someone/secret-plan", "--not-an-option"])

        traced = self.today_file(secret_root).read_text(encoding="utf-8")
        usage = self.today_file().read_text(encoding="utf-8")

        for written in (traced, usage):
            self.assertNotIn("/Users/someone/secret-plan", written)
            self.assertNotIn("s3cret-state", written)
            self.assertNotIn("--not-an-option", written)
            self.assertIn('"command_path":["tail"]', written)
        self.assertIn('"options":["--state-dir"]', traced)

    def test_option_value_that_spells_a_subcommand_is_not_promoted(self) -> None:
        parser = argparse.ArgumentParser(prog="asl")
        parser.add_argument("--state-dir")
        sub = parser.add_subparsers(dest="command")
        sub.add_parser("metrics")
        sub.add_parser("tail")

        shape = cli_trace.classify(parser, ["--state-dir", "metrics", "tail"])

        self.assertEqual(("tail",), shape.command_path)
        self.assertEqual(("--state-dir",), shape.options)

    def test_classification_ignores_unknown_and_post_separator_tokens(self) -> None:
        parser = argparse.ArgumentParser(prog="asl")
        sub = parser.add_subparsers(dest="command")
        leaf = sub.add_parser("run")
        leaf.add_argument("--json", action="store_true")
        leaf.add_argument("--harness")

        shape = cli_trace.classify(
            parser, ["run", "--unknown", "--harness=codex", "--", "--json"]
        )

        self.assertEqual(("run",), shape.command_path)
        self.assertEqual(("--harness",), shape.options)
