"""Shared constants and duration parsers for the overseer parser definitions."""

from __future__ import annotations

from .cli_parser_support import float_at_most

# overseer_decisions.HUMAN_TOPICS, restated: this parser imports no overseer
# module. `--raises` shows TOPIC as its metavar, which hides argparse's own
# choice listing, so the help text names them instead.
_HUMAN_TOPICS = ("acceptance", "scope", "design", "safety")
_HUMAN_TOPICS_HELP = ", ".join(_HUMAN_TOPICS)

# Every overseer leaf exits 0, 1 or 2 by its own contract (overseer_cli_common),
# which differs from the rest of `asl` in the one case a script is most likely
# to branch on: a plan nobody can see.
_OVERSEER_EXIT_STATUS = (
    "\n\nExit status: 0 when the leaf answered and found nothing wrong;\n"
    "1 for a substantive refusal (a withheld packet, a partial sweep,\n"
    "an unsettled action); 2 for a malformed invocation or unreadable input.\n"
    "A plan directory discovery has no record of, including one that does not\n"
    "exist, exits 2 with the snake_case reason `plan_unobserved`, unlike the\n"
    "`plan-not-found` exit 1 that other `asl` commands report."
)

# Ceilings for the overseer's durations. Each becomes a `timedelta` or a
# subprocess timeout, both of which overflow long before a float does, so a
# value past them is refused by name instead of crashing the leaf. A day bounds
# one watch invocation and its leases; an hour bounds one Agent Mux answer.
_MAX_WATCH_SECONDS = 86400.0
_MAX_TIMEOUT_SECONDS = 3600.0
_watch_seconds = float_at_most(_MAX_WATCH_SECONDS, allow_zero=True)
_positive_watch_seconds = float_at_most(_MAX_WATCH_SECONDS, allow_zero=False)
_timeout_seconds = float_at_most(_MAX_TIMEOUT_SECONDS, allow_zero=False)
