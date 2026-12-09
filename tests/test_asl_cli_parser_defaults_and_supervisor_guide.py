"""Parser defaults and the supervisor-guide / notify / outbox parser contracts."""

from __future__ import annotations

import argparse
import io
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout

from agent_session_loop import (
    cli,
    harnesses,
    mailbox_cli_notify,
    mailbox_cli_outbox,
    run_entry_resume,
    supervisor_guide,
)


class ParserDefaultsAndSupervisorGuideTests(unittest.TestCase):
    """Parser defaults and the supervisor-guide / notify / outbox parser contracts."""

    def test_every_valued_default_is_named_in_its_help(self) -> None:
        """A flag with a real default says it as ``(default: X)``.

        A default argparse fills in (``--harness`` is ``codex``) that the help
        leaves out is invisible to anyone choosing whether to pass the flag.
        """

        def walk(parser: argparse.ArgumentParser, path: tuple[str, ...]):
            yield path, parser
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    for name, child in action.choices.items():
                        yield from walk(child, (*path, name))

        missing = []
        unstandard = []
        for path, parser in walk(cli.build_parser("asl"), ()):
            for action in parser._actions:
                text = action.help or ""
                if re.search(r"\(default (?!:|and only supported:)", text):
                    unstandard.append((path, action.option_strings, text))
                default = action.default
                if (
                    text == argparse.SUPPRESS
                    or isinstance(default, bool)
                    or not isinstance(default, (str, int, float))
                    or default in ("", argparse.SUPPRESS)
                    or isinstance(action, argparse._StoreConstAction)
                ):
                    continue
                if "default" not in text.lower():
                    missing.append((path, action.option_strings, default))
        self.assertEqual([], missing)
        self.assertEqual([], unstandard)

    def test_commit_flags_are_mutually_exclusive(self) -> None:
        parser = cli.build_parser()
        stderr = io.StringIO()

        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            parser.parse_args(
                [
                    "run",
                    "/tmp/plan",
                    "--cwd",
                    "/tmp/repo",
                    "--commit-per-session",
                    "--commit-at-end",
                ]
            )

        self.assertEqual(2, raised.exception.code)
        self.assertIn("not allowed with argument", stderr.getvalue())

    def test_a_mistyped_command_gets_the_suggestion_without_the_full_list(
        self,
    ) -> None:
        parser = cli.build_parser()
        stderr = io.StringIO()

        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            parser.parse_args(["statsu"])

        self.assertEqual(2, raised.exception.code)
        message = stderr.getvalue()
        self.assertIn("maybe you meant 'status'?", message)
        self.assertIn("--help` for the full list", message)
        self.assertNotIn("choose from", message)
        self.assertNotIn("supervisor-guide", message)

    def test_an_unrecognizable_command_still_lists_the_choices(self) -> None:
        parser = cli.build_parser()
        stderr = io.StringIO()

        with redirect_stderr(stderr), self.assertRaises(SystemExit):
            parser.parse_args(["inbox", "zzz"])

        self.assertIn("choose from", stderr.getvalue())

    def test_control_receipt_waits_accept_the_mailbox_timeout_spelling(
        self,
    ) -> None:
        parser = cli.build_parser()
        for argv in (
            ["control", "abort", "/tmp/plan", "--wait"],
            ["control", "redirect", "/tmp/plan", "--text", "x"],
            ["control", "redirect-status", "/tmp/plan", "--wait-acknowledged"],
        ):
            for spelling in ("--timeout", "--wait-timeout"):
                with self.subTest(command=argv[1], spelling=spelling):
                    args = parser.parse_args([*argv, spelling, "5"])
                    self.assertEqual(5.0, args.wait_timeout)

    def test_text_sources_read_as_alternatives_but_conflict_in_the_handler(
        self,
    ) -> None:
        parser = cli.build_parser()
        for leaf, alternatives in (
            (["inbox", "reply"], "[--text TEXT | --text-stdin]"),
            (["inbox", "guidance"], "[--text TEXT | --text-stdin]"),
            (["notify"], "[--text-stdin | TEXT]"),
        ):
            with self.subTest(leaf=leaf):
                stdout = io.StringIO()
                with redirect_stdout(stdout), self.assertRaises(SystemExit):
                    parser.parse_args([*leaf, "--help"])
                self.assertIn(alternatives, " ".join(stdout.getvalue().split()))
        # Display only: argparse lets both through, so the handler can answer
        # the conflict as JSON `invalid-text-source` rather than exit 2.
        args = parser.parse_args(
            ["inbox", "reply", "/tmp/plan", "--to", "q", "--text", "a", "--text-stdin"]
        )
        self.assertEqual("a", args.text)
        self.assertTrue(args.text_stdin)

    def test_one_session_is_spelled_session_everywhere(self) -> None:
        parser = cli.build_parser()
        base = [
            "overseer", "act", "/tmp/plan", "--watcher-id", "w",
            "--operation", "resume", "--run-id", "r", "--incident-id", "1",
            "--token", "t", "--scope", "s",
        ]  # fmt: skip
        for spelling in ("--session", "--session-id"):
            with self.subTest(spelling=spelling):
                args = parser.parse_args([*base, spelling, "2.1"])
                self.assertEqual("2.1", args.session_id)

    def test_tail_and_backfill_accept_json(self) -> None:
        parser = cli.build_parser()
        self.assertTrue(parser.parse_args(["tail", "/tmp/plan", "--json"]).json)
        self.assertTrue(
            parser.parse_args(["backfill-progress", "/tmp/plan", "--json"]).json
        )

    def test_run_leaves_cwd_unset_and_doctor_defaults_to_current_directory(
        self,
    ) -> None:
        parser = cli.build_parser()

        run_args = parser.parse_args(["run", "/tmp/plan"])
        self.assertIsNone(run_args.cwd)

        doctor_args = parser.parse_args(
            ["doctor", "--harness", "codex", "--plan-dir", "/tmp/plan"]
        )
        self.assertEqual(".", doctor_args.cwd)

    def test_run_and_doctor_default_to_unsafe_bypass_with_opt_out(self) -> None:
        parser = cli.build_parser()

        run_args = parser.parse_args(["run", "/tmp/plan"])
        self.assertTrue(run_args.unsafe_bypass)

        run_explicit_args = parser.parse_args(["run", "/tmp/plan", "--unsafe-bypass"])
        self.assertTrue(run_explicit_args.unsafe_bypass)

        run_safe_args = parser.parse_args(["run", "/tmp/plan", "--no-unsafe-bypass"])
        self.assertFalse(run_safe_args.unsafe_bypass)

        doctor_args = parser.parse_args(
            ["doctor", "--harness", "codex", "--plan-dir", "/tmp/plan"]
        )
        self.assertTrue(doctor_args.unsafe_bypass)

        doctor_safe_args = parser.parse_args(
            [
                "doctor",
                "--harness",
                "codex",
                "--plan-dir",
                "/tmp/plan",
                "--no-unsafe-bypass",
            ]
        )
        self.assertFalse(doctor_safe_args.unsafe_bypass)

    def test_run_mailbox_defaults_active_capable_with_explicit_opt_out(self) -> None:
        parser = cli.build_parser()

        default_args = parser.parse_args(["run", "/tmp/plan"])
        disabled_args = parser.parse_args(["run", "/tmp/plan", "--no-mailbox"])

        self.assertFalse(default_args.no_mailbox)
        self.assertTrue(disabled_args.no_mailbox)
        self.assertIn("no_mailbox", run_entry_resume._RESUME_OVERLAY_DESTS)

    def test_notify_and_outbox_include_parser_contract(self) -> None:
        parser = cli.build_parser()

        notify_args = parser.parse_args(
            [
                "notify",
                "/tmp/plan",
                "checkpoint",
                "--state-dir",
                "/tmp/state",
                "--json",
            ]
        )
        self.assertEqual("checkpoint", notify_args.text)
        self.assertFalse(notify_args.text_stdin)
        self.assertEqual(
            "mailbox_cli_notify:notify_from_args",
            notify_args.handler_ref,
        )
        self.assertIs(
            mailbox_cli_notify.notify_from_args,
            cli.resolve_handler(notify_args),
        )

        stdin_args = parser.parse_args(["notify", "/tmp/plan", "--text-stdin"])
        self.assertIsNone(stdin_args.text)
        self.assertTrue(stdin_args.text_stdin)

        default_wait = parser.parse_args(["outbox", "wait", "/tmp/plan"])
        self.assertEqual("questions", default_wait.include)
        for include in ("questions", "notices", "all"):
            with self.subTest(include=include):
                wait_args = parser.parse_args(
                    [
                        "outbox",
                        "wait",
                        "/tmp/plan",
                        "--include",
                        include,
                    ]
                )
                self.assertEqual(include, wait_args.include)

    def test_outbox_supervise_parser_contract(self) -> None:
        parser = cli.build_parser()
        launch = "3d483756-71fb-4eed-8d10-a1f929dcf623"

        supervise_args = parser.parse_args(
            ["outbox", "supervise", "/tmp/plan", "--supervision-id", launch]
        )
        self.assertEqual(launch, supervise_args.supervision_id)
        self.assertEqual(550.0, supervise_args.timeout)
        self.assertEqual(
            "mailbox_cli_outbox:outbox_supervise_from_args",
            supervise_args.handler_ref,
        )
        self.assertIs(
            mailbox_cli_outbox.outbox_supervise_from_args,
            cli.resolve_handler(supervise_args),
        )
        # The cursor is persisted and the mode is fixed, so neither knob exists.
        self.assertFalse(hasattr(supervise_args, "since"))
        self.assertFalse(hasattr(supervise_args, "include"))

        for argv in (
            ["outbox", "supervise", "/tmp/plan"],
            ["outbox", "supervise", "/tmp/plan", "--since", "2"],
            ["outbox", "supervise", "/tmp/plan", "--include", "all"],
        ):
            with (
                self.subTest(argv=argv),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                parser.parse_args(argv)
            self.assertEqual(2, raised.exception.code)

    def test_supervisor_guide_parser_contract(self) -> None:
        parser = cli.build_parser()

        defaults = parser.parse_args(["supervisor-guide"])
        self.assertEqual("auto", defaults.harness)
        self.assertFalse(defaults.json)
        self.assertEqual(
            "supervisor_guide:supervisor_guide_from_args",
            defaults.handler_ref,
        )
        self.assertIs(
            supervisor_guide.supervisor_guide_from_args,
            cli.resolve_handler(defaults),
        )

        for harness in harnesses.HARNESS_NAMES:
            with self.subTest(harness=harness):
                args = parser.parse_args(
                    ["supervisor-guide", "--harness", harness, "--json"]
                )
                self.assertEqual(harness, args.harness)
                self.assertTrue(args.json)

        # The handler refuses an unknown harness, so --json keeps its envelope.
        rejected = parser.parse_args(["supervisor-guide", "--harness", "nope"])
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(1, supervisor_guide.supervisor_guide_from_args(rejected))
        self.assertIn("--harness must be one of auto, ", stderr.getvalue())

        root_help = io.StringIO()
        with redirect_stdout(root_help), self.assertRaises(SystemExit) as printed:
            parser.parse_args(["--help"])
        self.assertEqual(0, printed.exception.code)
        self.assertIn("supervisor-guide", root_help.getvalue())
