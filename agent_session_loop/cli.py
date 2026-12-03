"""Command-line interface for agent-session-loop.

This module assembles the parser from the ``cli_parser_*`` modules and resolves
subcommand handlers lazily from their ``handler_ref``."""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Callable, Sequence

from . import __version__, cli_trace, control_plane_failures
from .cli_defaults import _INTERRUPTED_EXIT, program_name
from .cli_parser_assurance import _add_assurance_commands
from .cli_parser_control import _add_control_commands
from .cli_parser_integrations import (
    _add_agent_mux_commands,
    _add_bridge_commands,
    _add_diagnostics_commands,
)
from .cli_parser_mailbox import (
    _add_inbox_commands,
    _add_outbox_commands,
    _add_worker_message_commands,
)
from .cli_parser_maintenance import (
    _add_maintenance_commands,
    _add_state_commands,
    _add_storage_commands,
)
from .cli_parser_overseer import _add_overseer_commands
from .cli_parser_plan_authoring import _add_plan_authoring_commands
from .cli_parser_recovery import (
    _add_progress_commands,
    _add_workspace_recovery_commands,
)
from .cli_parser_run import (
    _add_check_commands,
    _add_run_commands,
    _add_run_inspection_commands,
)
from .cli_parser_support import _AgentSessionLoopArgumentParser

#: The few commands a person types, ahead of the full list: most of what
#: follows in ``--help`` is plumbing for supervisors, recovery and storage.
_ROOT_DESCRIPTION = """\
Run split agent session plans one session at a time.

everyday commands:
  {prog}                     what is running, what needs you, what just finished
  {prog} prepare PLAN.md     turn a plan into a loop-ready plan directory
  {prog} retro check PLAN    what earlier runs warn about before it runs
  {prog} run PLAN_DIR        run it (use the command prepare prints)
  {prog} status PLAN         where one plan stands
  {prog} tail PLAN           follow a run as it happens
  {prog} sessions            running and recent sessions across plans
  {prog} plans               every known plan

PLAN is a plan directory, the id `{prog} sessions` prints, a prefix of that
id, or a word from the plan's title. The complete list follows.
"""


_HOME_COMMAND = "home"


def build_parser(prog: str = "agent-session-loop") -> argparse.ArgumentParser:
    parser = _AgentSessionLoopArgumentParser(
        prog=prog,
        description=_ROOT_DESCRIPTION.format(prog=prog),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    _add_run_commands(subparsers)
    _add_run_inspection_commands(subparsers)
    _add_check_commands(subparsers)
    _add_plan_authoring_commands(subparsers)
    _add_storage_commands(subparsers)
    _add_maintenance_commands(subparsers)
    _add_state_commands(subparsers)
    _add_workspace_recovery_commands(subparsers)
    _add_progress_commands(subparsers)
    _add_bridge_commands(subparsers)
    _add_agent_mux_commands(subparsers)
    _add_diagnostics_commands(subparsers)
    _add_overseer_commands(subparsers)
    _add_control_commands(subparsers)
    _add_inbox_commands(subparsers)
    _add_worker_message_commands(subparsers)
    _add_outbox_commands(subparsers)
    _add_assurance_commands(subparsers)

    return parser


def resolve_handler(
    args: argparse.Namespace,
) -> Callable[[argparse.Namespace], int]:
    """Import and return the handler named by ``args.handler_ref``.

    Handlers are stored on the parser as ``"module:function"`` strings and only
    resolved when a command actually dispatches, so building or parsing the CLI
    never imports the heavy handler modules (runner, review, ...).
    """
    module_name, _, attr = args.handler_ref.partition(":")
    module = importlib.import_module(f".{module_name}", __package__)
    return getattr(module, attr)


def _finish(
    invocation: cli_trace.Invocation,
    args: argparse.Namespace,
    *,
    exit_code: int | None,
    outcome: str,
    exception: BaseException | None = None,
) -> None:
    """Close the trace pair and report a failed worker control command."""
    invocation.finish(exit_code=exit_code, outcome=outcome, exception=exception)
    control_plane_failures.record(
        getattr(args, "handler_ref", None),
        outcome=outcome,
        exit_code=exit_code,
        exception=exception,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser(prog=program_name())
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv:
        # Arriving with nothing to say is a question, not a usage error:
        # answer it with the home screen.
        raw_argv = [_HOME_COMMAND]
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exit_request:
        cli_trace.record_parser_exit(parser, raw_argv, exit_request.code)
        raise
    invocation = cli_trace.start(
        parser, raw_argv, state_dir=getattr(args, "state_dir", None)
    )
    try:
        exit_code = resolve_handler(args)(args)
    except KeyboardInterrupt:
        _finish(
            invocation,
            args,
            exit_code=_INTERRUPTED_EXIT,
            outcome=cli_trace.OUTCOME_INTERRUPTED,
        )
        return _INTERRUPTED_EXIT
    except SystemExit as exit_request:
        raised_code = cli_trace.normalize_exit_code(exit_request.code)
        _finish(
            invocation,
            args,
            exit_code=raised_code,
            outcome=cli_trace.outcome_for_exit_code(raised_code),
        )
        raise
    except Exception as error:
        _finish(
            invocation,
            args,
            exit_code=None,
            outcome=cli_trace.OUTCOME_EXCEPTION,
            exception=error,
        )
        raise
    _finish(
        invocation,
        args,
        exit_code=exit_code,
        outcome=cli_trace.outcome_for_exit_code(exit_code),
    )
    return exit_code
