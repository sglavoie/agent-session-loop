"""Parser definitions for the ``asl retro`` commands."""

from __future__ import annotations

import argparse

from .cli_defaults import _RETRO_DEFAULT_SINCE_DAYS
from .cli_parser_support import _AgentSessionLoopArgumentParser


def _add_retro_shared_args(
    parser: argparse.ArgumentParser, *, suppress: bool = False
) -> None:
    """``--since-days``, ``--state-dir`` and ``--json`` for every retro command.

    A leaf repeats them with suppressed defaults, so a flag given before the
    leaf name (``asl retro --json check PLAN``) is not reset by the leaf.
    """

    def default(value: object) -> object:
        return argparse.SUPPRESS if suppress else value

    parser.add_argument(
        "--since-days",
        type=int,
        metavar="DAYS",
        default=default(_RETRO_DEFAULT_SINCE_DAYS),
        help=(f"Days of run history to mine (default: {_RETRO_DEFAULT_SINCE_DAYS})"),
    )
    parser.add_argument(
        "--state-dir",
        metavar="DIR",
        default=default(None),
        help="Override operational state directory",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=default(False),
        help="Print machine-readable JSON output",
    )


def _add_retro_commands(
    subparsers: argparse._SubParsersAction[_AgentSessionLoopArgumentParser],
) -> None:
    """``asl retro``: failure patterns mined from earlier runs."""
    retro_parser = subparsers.add_parser(
        "retro",
        help=(
            "Mine earlier runs for recurring failures (flaky or slow "
            "verification commands, repeated pauses and rejections) and match "
            "them against a plan before it runs."
        ),
        description=(
            "Mine the persisted run corpus for failure patterns that keep "
            "coming back: verification commands that fail often, run long or "
            "time out, and pause or rejection reasons that recur in one "
            "repository. With no subcommand, list the patterns with their "
            "evidence and advice. `retro check PLAN` reports the ones that apply "
            "to a plan's pending sessions, plus any check whose timeout is "
            "below what the same command needed before. `retro accept` and "
            "`retro dismiss` record a verdict: accepted patterns become "
            "warnings, dismissed ones stop being shown. Reads the corpus only; "
            "decisions live in <state root>/retro/decisions.json."
        ),
    )
    _add_retro_shared_args(retro_parser)
    retro_parser.add_argument(
        "--family",
        choices=("check", "pause", "rejection"),
        help="Only list patterns of this family",
    )
    retro_parser.add_argument(
        "--all",
        action="store_true",
        help="Also list settled and dismissed patterns",
    )
    retro_parser.set_defaults(handler_ref="retro_cli:retro_from_args")
    retro_sub = retro_parser.add_subparsers(
        dest="retro_command", required=False, metavar="COMMAND"
    )

    check_parser = retro_sub.add_parser(
        "check",
        help=(
            "Report the run-history patterns and timeout risks that apply to "
            "one plan's pending sessions."
        ),
    )
    check_parser.add_argument(
        "plan_dir",
        metavar="PLAN",
        help="Plan directory, or a plan id, id prefix or title word",
    )
    check_parser.add_argument(
        "--cwd",
        default=".",
        help=(
            "Repository root for a legacy plan or workspace root for a "
            "registered plan (default: current directory)"
        ),
    )
    check_parser.add_argument(
        "--all",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Also report settled and dismissed patterns",
    )
    _add_retro_shared_args(check_parser, suppress=True)
    check_parser.set_defaults(handler_ref="retro_cli:retro_check_from_args")

    for action, summary in (
        ("accept", "Accept a pattern: `retro check` reports it as a warning."),
        ("dismiss", "Dismiss a pattern: stop reporting it."),
        ("forget", "Clear the recorded decision for a pattern."),
    ):
        decide_parser = retro_sub.add_parser(action, help=summary)
        decide_parser.add_argument(
            "pattern_id", metavar="PATTERN_ID", help="Pattern id from `asl retro`"
        )
        if action != "forget":
            decide_parser.add_argument(
                "--note", help="Why, recorded beside the decision"
            )
        _add_retro_shared_args(decide_parser, suppress=True)
        decide_parser.set_defaults(handler_ref="retro_cli:retro_decide_from_args")
