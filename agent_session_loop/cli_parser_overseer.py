"""Parser definitions for the overseer commands."""

from __future__ import annotations

import argparse

from .cli_parser_overseer_act import _add_overseer_act_commands
from .cli_parser_overseer_observe import _add_overseer_observe_commands
from .cli_parser_overseer_support import _OVERSEER_EXIT_STATUS
from .cli_parser_support import _AgentSessionLoopArgumentParser, _group_epilogue


def _add_overseer_commands(
    subparsers: argparse._SubParsersAction[_AgentSessionLoopArgumentParser],
) -> None:
    """The nested `asl overseer` group."""
    overseer_parser = subparsers.add_parser(
        "overseer",
        help="Watch authorized runs on behalf of an invoked overseer host agent.",
        epilog=_group_epilogue("overseer", "asl overseer scan --help")
        + _OVERSEER_EXIT_STATUS,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    overseer_sub = overseer_parser.add_subparsers(
        dest="overseer_command", required=True, metavar="COMMAND"
    )
    _add_overseer_observe_commands(overseer_sub)
    _add_overseer_act_commands(overseer_sub)
