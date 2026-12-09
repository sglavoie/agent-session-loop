"""Parser definitions for the run, run-inspection and check commands."""

from __future__ import annotations

import argparse

from . import harnesses, run_flags, session_overview, tail
from .cli_parser_check import (  # noqa: F401
    _add_check_commands,
)
from .cli_parser_support import (
    _AgentSessionLoopArgumentParser,
)


def _add_run_commands(
    subparsers: argparse._SubParsersAction[_AgentSessionLoopArgumentParser],
) -> None:
    """`asl run`, the loop itself."""
    run_parser = subparsers.add_parser(
        "run",
        help="Run a split plan's pending sessions, one harness turn at a time.",
    )
    run_flags.add_run_arguments(run_parser, mode="cli")
    run_parser.set_defaults(handler_ref="runner:run_from_args")


def _add_run_inspection_commands(
    subparsers: argparse._SubParsersAction[_AgentSessionLoopArgumentParser],
) -> None:
    """Read-only views of a run: guide, questions, verdict, status, tail, sessions."""
    supervisor_guide_parser = subparsers.add_parser(
        "supervisor-guide",
        help=(
            "Print the canonical supervisor workflow: skill invocation, "
            "detached helper launch, mailbox operations, and leaf help."
        ),
    )
    # Validated by the handler, so an unknown harness keeps its JSON
    # `input-error` under --json instead of argparse's plain-text exit 2.
    supervisor_guide_parser.add_argument(
        "--harness",
        metavar="{" + ",".join(("auto", *harnesses.HARNESS_NAMES)) + "}",
        default="auto",
        help=(
            "Harness whose skill invocation to show; 'auto' detects the "
            "invoking harness and falls back to every candidate when detection "
            "is absent or ambiguous (default: auto)"
        ),
    )
    supervisor_guide_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output",
    )
    supervisor_guide_parser.set_defaults(
        handler_ref="supervisor_guide:supervisor_guide_from_args",
    )

    questions_parser = subparsers.add_parser(
        "questions",
        help=(
            "Print a resolver prompt for the latest paused run so a second "
            "agent can collect a reply suitable for `asl run --resume --reply`."
        ),
    )
    questions_parser.add_argument(
        "plan_dir",
        metavar="PLAN_DIR_OR_ID",
        help=(
            "Split plan directory whose paused run to inspect, or the compact "
            "plan label printed after 'plan' by 'asl sessions'"
        ),
    )
    questions_parser.add_argument(
        "--state-dir",
        metavar="DIR",
        help="Override operational state directory",
    )
    questions_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output",
    )
    questions_parser.set_defaults(handler_ref="qna:questions_from_args")

    review_verdict_parser = subparsers.add_parser(
        "review-verdict",
        help=(
            "Print the authoritative final-review verdict: full untruncated "
            "findings and summary, continuation evaluation, and remediation "
            "commands."
        ),
    )
    review_verdict_parser.add_argument(
        "plan_dir",
        metavar="PLAN_DIR_OR_ID",
        help=(
            "Split plan directory whose review verdict to inspect, or the compact "
            "plan label printed after 'plan' by 'asl sessions'"
        ),
    )
    review_verdict_parser.add_argument(
        "--state-dir",
        metavar="DIR",
        help="Override operational state directory",
    )
    review_verdict_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output",
    )
    review_verdict_parser.set_defaults(handler_ref="review:review_verdict_from_args")

    status_parser = subparsers.add_parser(
        "status",
        help="Show a plan's sessions, their handoff status, and the runner's state.",
    )
    status_parser.add_argument(
        "plan_dir",
        metavar="PLAN_DIR_OR_ID",
        help=(
            "Split plan directory to inspect, or the compact plan label "
            "printed after 'plan' by 'asl sessions'"
        ),
    )
    status_parser.add_argument(
        "--state-dir",
        metavar="DIR",
        help="Override operational state directory",
    )
    status_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output",
    )
    status_parser.set_defaults(handler_ref="state_status:status_from_args")

    tail_parser = subparsers.add_parser(
        "tail",
        help="Show and follow a plan's run events and harness logs.",
    )
    tail_parser.add_argument(
        "plan_dir",
        metavar="PLAN_DIR_OR_ID",
        help=(
            "Split plan directory to tail, or the compact plan label "
            "printed after 'plan' by 'asl sessions'"
        ),
    )
    tail_parser.add_argument(
        "--state-dir",
        metavar="DIR",
        help="Override operational state directory",
    )
    tail_parser.add_argument(
        "--lines",
        type=int,
        default=tail.DEFAULT_LINES,
        metavar="N",
        help=(
            "Recent activity lines to show before following "
            f"(default: {tail.DEFAULT_LINES})"
        ),
    )
    tail_parser.add_argument(
        "--no-follow",
        action="store_true",
        help="Print recent activity and exit without waiting",
    )
    tail_parser.add_argument(
        "--all",
        action="store_true",
        help=(
            "Also show routine bookkeeping events (finalization heartbeats, "
            "accepted Agent Mux deliveries, conversation continuations), "
            "which are hidden by default"
        ),
    )
    tail_parser.add_argument(
        "--json",
        action="store_true",
        help=(
            "Print the run's event records as JSON lines, one per line, "
            "instead of formatted activity and harness logs"
        ),
    )
    tail_parser.set_defaults(handler_ref="tail:tail_from_args")

    sessions_help = (
        "Show running and recent ASL-managed sessions across plan directories."
    )
    sessions_parser = subparsers.add_parser("sessions", help=sessions_help)
    sessions_parser.add_argument(
        "--running",
        action="store_true",
        help="Show only currently running sessions",
    )
    sessions_parser.add_argument(
        "--recent",
        action="store_true",
        help="Show only recently completed sessions",
    )
    sessions_parser.add_argument(
        "--limit",
        type=int,
        default=session_overview.DEFAULT_RECENT_LIMIT,
        help=(
            "Maximum recent rows to show "
            f"(default: {session_overview.DEFAULT_RECENT_LIMIT})"
        ),
    )
    sessions_parser.add_argument(
        "--state-dir",
        metavar="DIR",
        help="Override operational state directory",
    )
    sessions_parser.add_argument(
        "--verbose",
        action="store_true",
        help="Use full plan directory paths in text output",
    )
    sessions_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output",
    )
    sessions_parser.set_defaults(handler_ref="session_overview:sessions_from_args")
