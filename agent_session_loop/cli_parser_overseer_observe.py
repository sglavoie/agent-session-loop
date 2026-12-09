"""The read-only overseer leaves: scan, watch and inspect."""

from __future__ import annotations

import argparse

from .cli_parser_overseer_support import (
    _positive_watch_seconds,
    _timeout_seconds,
    _watch_seconds,
)
from .cli_parser_support import (
    _AgentSessionLoopArgumentParser,
    int_in_range,
    non_blank_text,
    non_negative_float,
    positive_int,
)


def _add_overseer_observe_commands(
    overseer_sub: argparse._SubParsersAction[_AgentSessionLoopArgumentParser],
) -> None:
    """The read-only overseer leaves: scan, watch and inspect."""
    overseer_scan_parser = overseer_sub.add_parser(
        "scan",
        help="List every run discovery can see and why each is or is not in play.",
        description=(
            "Report the fleet as ASL's own discovery sees it: every plan under "
            "the state root, its run, its lifecycle, whether it is eligible and "
            "the reasons it is not. Discovery only -- no run's content is read, "
            "so Agent Mux is not consulted and a plan listed as eligible here may "
            "still be refused the moment `asl overseer watch` asks about it. "
            "Exits nonzero when the view is partial, so a caller cannot read "
            "'nothing to do' out of 'could not look'."
        ),
    )
    overseer_scan_parser.add_argument(
        "--plan",
        dest="plans",
        action="append",
        metavar="PLAN_DIR",
        help="Limit the listing to this plan (repeatable)",
    )
    overseer_scan_parser.add_argument(
        "--project",
        dest="projects",
        action="append",
        metavar="DIR",
        help="Limit the listing to runs inside this project directory (repeatable)",
    )
    overseer_scan_parser.add_argument(
        "--pause-window-hours",
        type=non_negative_float,
        metavar="HOURS",
        help="How far back a pause still counts as recent (default: 24)",
    )
    overseer_scan_parser.add_argument(
        "--state-dir",
        metavar="DIR",
        help="Override operational state directory",
    )
    overseer_scan_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output",
    )
    overseer_scan_parser.set_defaults(handler_ref="overseer_cli:scan_from_args")

    overseer_watch_parser = overseer_sub.add_parser(
        "watch",
        help="Enroll the runs Agent Mux authorizes and hold a watch lease on each.",
        description=(
            "Sweep the fleet, ask Agent Mux about each plan in scope, and take a "
            "lease on the ones it authorizes. One sweep by default; "
            "`--for-seconds` keeps sweeping until the deadline, which is how "
            "runs that start mid-invocation and pauses that become eligible "
            "mid-invocation get picked up without re-invoking anything. "
            "`--release` hands every lease this watcher holds back, which is "
            "what ending an invocation means: an abandoned lease does expire, "
            "but not before it has kept another watcher out for its whole term. "
            "Exits nonzero when a sweep did not reach every plan it wanted to."
        ),
    )
    overseer_watch_parser.add_argument(
        "--watcher-id",
        required=True,
        type=non_blank_text,
        help="Stable identity for this invocation; leases are held under it",
    )
    overseer_watch_parser.add_argument(
        "--plan",
        dest="plans",
        action="append",
        metavar="PLAN_DIR",
        help="Watch only this plan (repeatable); naming a plan relaxes the age window",
    )
    overseer_watch_parser.add_argument(
        "--project",
        dest="projects",
        action="append",
        metavar="DIR",
        help="Watch only runs inside this project directory (repeatable)",
    )
    overseer_watch_parser.add_argument(
        "--for-seconds",
        type=_watch_seconds,
        metavar="SECONDS",
        help=(
            "Keep sweeping for this long instead of running a single sweep; "
            "leases stay held afterwards until --release or --lease-seconds "
            "runs out"
        ),
    )
    overseer_watch_parser.add_argument(
        "--interval-seconds",
        type=_watch_seconds,
        metavar="SECONDS",
        default=15.0,
        help="Wait this long between sweeps under --for-seconds (default: 15)",
    )
    overseer_watch_parser.add_argument(
        "--sweep-seconds",
        type=_positive_watch_seconds,
        metavar="SECONDS",
        default=60.0,
        help=(
            "Budget for one sweep; plans not reached are reported deferred "
            "(default: 60)"
        ),
    )
    overseer_watch_parser.add_argument(
        "--lease-seconds",
        type=_positive_watch_seconds,
        metavar="SECONDS",
        default=300.0,
        help="How long each watch lease is held before it expires (default: 300)",
    )
    overseer_watch_parser.add_argument(
        "--pause-window-hours",
        type=non_negative_float,
        metavar="HOURS",
        help="How far back a pause still counts as recent (default: 24)",
    )
    overseer_watch_parser.add_argument(
        "--release",
        action="store_true",
        help="Release every lease this watcher holds and exit",
    )
    overseer_watch_parser.add_argument(
        "--timeout",
        "--wait-timeout",
        dest="timeout",
        type=_timeout_seconds,
        default=10.0,
        metavar="SECONDS",
        help="Seconds to wait for each Agent Mux authorization (default: 10)",
    )
    overseer_watch_parser.add_argument(
        "--state-dir",
        metavar="DIR",
        help="Override operational state directory",
    )
    overseer_watch_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output",
    )
    overseer_watch_parser.set_defaults(handler_ref="overseer_cli:watch_from_args")

    overseer_inspect_parser = overseer_sub.add_parser(
        "inspect",
        help="Open an incident and capture a bounded packet of a run's context.",
        description=(
            "Ask Agent Mux for context access, then capture what the host needs "
            "to reason about one run: the pending questions, the run's own "
            "summary of itself, and what could not be read. The packet is a "
            "summary, not a transcript. `--expand` widens exactly one named "
            "source at a time under a published character and record ceiling, "
            "so context grows because the host asked for something and not "
            "because a run happened to be verbose. The printed `scope` and "
            "`token` are what `asl overseer act` must be given later; they are "
            "captured here so a run that moves in between produces a stale "
            "action refusal instead of an action aimed at a state that is gone."
        ),
    )
    overseer_inspect_parser.add_argument(
        "plan_dir", metavar="PLAN_DIR", help="Plan directory to inspect"
    )
    overseer_inspect_parser.add_argument(
        "--kind",
        default="question_pending",
        help="Why this incident is being opened (default: question_pending)",
    )
    overseer_inspect_parser.add_argument(
        "--summary",
        default="",
        help="One line recording what the host is looking into",
    )
    overseer_inspect_parser.add_argument(
        "--incident-id",
        type=positive_int,
        metavar="ID",
        help="Reload this existing incident instead of opening a new one",
    )
    overseer_inspect_parser.add_argument(
        "--expand",
        action="append",
        # The closed vocabulary is overseer_context.SOURCE_KINDS; it is repeated
        # here rather than imported so `asl --help` stays off the heavy modules.
        choices=(
            "status",
            "questions",
            "run_config",
            "verification",
            "worker_changes",
            "supervision",
        ),
        help="Widen one recorded source of the packet (repeatable)",
    )
    overseer_inspect_parser.add_argument(
        "--limit",
        # overseer_context.MAX_EXCERPT_CHARS, restated like the choices above:
        # the ceiling the packet advertises is the most a host may ask for.
        type=int_in_range(1, 4000),
        metavar="CHARS",
        default=4000,
        help="Character ceiling for each expansion, at most 4000 (the default)",
    )
    overseer_inspect_parser.add_argument(
        "--timeout",
        "--wait-timeout",
        dest="timeout",
        type=_timeout_seconds,
        default=10.0,
        metavar="SECONDS",
        help="Seconds to wait for the Agent Mux authorization (default: 10)",
    )
    overseer_inspect_parser.add_argument(
        "--state-dir",
        metavar="DIR",
        help="Override operational state directory",
    )
    overseer_inspect_parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON output",
    )
    overseer_inspect_parser.set_defaults(handler_ref="overseer_cli:inspect_from_args")
