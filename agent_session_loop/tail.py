"""Follow live agent-session-loop state, events, and harness logs."""

from __future__ import annotations

import argparse
import json
import sys
import threading
from pathlib import Path
from typing import Any

from . import (
    cli_common,
    cli_trace_notes,
    events,
    plans_errors,
    plans_snapshot,
    responses,
    state,
    tail_logs,
    tail_models,
    tail_records,
)
from .cli_defaults import program_name
from .cli_parser_support import POSITIVE_INTEGER, flag_refusal
from .tail_control_messages import (
    _ABORT_TERMINAL_ACTIONS,
    _abort_details,
    _abort_grace_remaining,
    _format_local_datetime,
    _format_session_label,
    _mailbox_message,
    _progress_commit_label,
    _run_control_message,
    _run_started_message,
)
from .tail_event_messages import (
    _event_line,
    _event_message,
)
from .tail_follow import (
    TailFollower,
    _has_run_finished,
    _state_for_run,
    _state_run_finished,
    _TailFollowLoop,
    follow_events,
)
from .tail_logs import (
    _active_targets,
    _add_log_targets,
    _discover_targets,
    _emit_recent,
    _int_sort_key,
    _log_prefix,
    _print_lines,
    _read_log_lines,
    _read_new_log_text,
    _session_sort_key,
    _set_offsets_to_last_line,
    _target_key,
)
from .tail_models import (
    DEFAULT_LINES,
    POLL_INTERVAL_SECONDS,
    TailError,
    TextSink,
)
from .tail_records import (
    _event_records_for_run,
    _latest_run_id,
    _matches_run,
    _payload,
    _read_event_records,
    _read_json_file,
    _record_run_id,
    _state_run_id,
)

__all__ = [
    "follow_events",
    "TailFollower",
    "tail_plan",
    "tail_from_args",
    "_ABORT_TERMINAL_ACTIONS",
    "_abort_details",
    "_abort_grace_remaining",
    "_format_local_datetime",
    "_format_session_label",
    "_mailbox_message",
    "_progress_commit_label",
    "_run_control_message",
    "_run_started_message",
    "_event_line",
    "_event_message",
    "_active_targets",
    "_add_log_targets",
    "_discover_targets",
    "_emit_recent",
    "_int_sort_key",
    "_log_prefix",
    "_print_lines",
    "_read_log_lines",
    "_read_new_log_text",
    "_session_sort_key",
    "_set_offsets_to_last_line",
    "_target_key",
    "DEFAULT_LINES",
    "POLL_INTERVAL_SECONDS",
    "TailError",
    "TextSink",
    "_event_records_for_run",
    "_latest_run_id",
    "_matches_run",
    "_payload",
    "_read_event_records",
    "_read_json_file",
    "_record_run_id",
    "_state_run_id",
]


def tail_plan(
    plan_dir: str | Path,
    *,
    state_dir: str | Path | None = None,
    lines: int = tail_models.DEFAULT_LINES,
    follow: bool = True,
    out: tail_models.TextSink = sys.stdout,
    poll_interval: float = tail_models.POLL_INTERVAL_SECONDS,
    show_routine: bool = True,
) -> None:
    """Print recent activity and optionally follow live events/logs.

    ``show_routine`` false hides heartbeat and accepted-delivery bookkeeping;
    the CLI passes that unless ``--all`` is given.
    """
    if lines <= 0:
        raise tail_models.TailInputError(
            flag_refusal("--lines", POSITIVE_INTEGER, lines)
        )

    snapshot = plans_snapshot.inspect_plan(plan_dir)
    plan_state = state.plan_state_dir(snapshot.plan_dir, state_dir)
    state_path = plan_state / events.STATE_FILE_NAME
    events_path = plan_state / events.EVENTS_FILE_NAME
    tail_records._require_readable_events(events_path)
    batches = follow_events(events_path)
    records = next(batches)
    state_payload = tail_records._read_json_file(state_path)
    run_id = tail_records._latest_run_id(state_payload, records)
    selected_state = _state_for_run(state_payload, run_id)
    targets: dict[str, dict[str, Any]] = {}
    offsets: dict[str, int] = {}
    initial_finished = _has_run_finished(records, run_id) or _state_run_finished(
        selected_state
    )

    # A line still being written is left for the follow to print whole; only a
    # replay nothing follows prints it as it stands.
    tail_logs._emit_recent(
        records=records,
        state_payload=selected_state,
        run_id=run_id,
        lines=lines,
        out=out,
        targets=targets,
        offsets=offsets,
        final=not follow or initial_finished,
        show_routine=show_routine,
    )

    if not follow:
        return

    stop_event = threading.Event()
    follow_loop = _TailFollowLoop(
        state_path=state_path,
        batches=batches,
        run_id=run_id,
        targets=targets,
        offsets=offsets,
        out=out,
        poll_interval=poll_interval,
        stop_event=stop_event,
        initial_finished=initial_finished,
        show_routine=show_routine,
    )
    follow_loop.run()


def tail_plan_json(
    plan_dir: str | Path,
    *,
    state_dir: str | Path | None = None,
    lines: int = tail_models.DEFAULT_LINES,
    follow: bool = True,
    out: tail_models.TextSink = sys.stdout,
    poll_interval: float = tail_models.POLL_INTERVAL_SECONDS,
    stop_event: threading.Event | None = None,
) -> None:
    """Print the latest run's event records as JSON lines, then follow them.

    The structured twin of :func:`tail_plan`: one ``events.jsonl`` record per
    line, the last ``lines`` of the run first, then each new one until the run
    finishes. Harness log lines are text and stay with the text form. The
    first batch of :func:`follow_events` is the initial read, so no record
    lands between reading the journal and starting to follow it.
    """
    if lines <= 0:
        raise tail_models.TailInputError(
            flag_refusal("--lines", POSITIVE_INTEGER, lines)
        )

    snapshot = plans_snapshot.inspect_plan(plan_dir)
    plan_state = state.plan_state_dir(snapshot.plan_dir, state_dir)
    state_path = plan_state / events.STATE_FILE_NAME
    events_path = plan_state / events.EVENTS_FILE_NAME
    tail_records._require_readable_events(events_path)
    batches = follow_events(events_path)
    records = next(batches)
    state_payload = tail_records._read_json_file(state_path)
    run_id = tail_records._latest_run_id(state_payload, records)

    def emit(batch: list[dict[str, Any]]) -> bool:
        finished = False
        for record in batch:
            if not tail_records._matches_run(record, run_id):
                continue
            out.write(json.dumps(record, sort_keys=True) + "\n")
            finished = finished or record.get("name") == "run_finished"
        out.flush()
        return finished

    recent = [record for record in records if tail_records._matches_run(record, run_id)]
    finished = (
        emit(recent[-lines:])
        or _has_run_finished(records, run_id)
        or _state_run_finished(_state_for_run(state_payload, run_id))
    )
    stop = stop_event or threading.Event()
    while follow and not finished and not stop.is_set():
        if stop.wait(poll_interval):
            break
        new_records = next(batches)
        state_payload = tail_records._read_json_file(state_path)
        if run_id is None:
            run_id = tail_records._latest_run_id(state_payload, new_records)
        finished = emit(new_records) or _state_run_finished(
            _state_for_run(state_payload, run_id)
        )


def tail_from_args(args: argparse.Namespace) -> int:
    """Tail plan activity from CLI arguments."""
    as_json = bool(getattr(args, "json", False))
    if not cli_common.resolve_plan_dir_argument(
        args, command_name="tail", text_label="tail"
    ):
        return 1
    try:
        if as_json:
            tail_plan_json(
                args.plan_dir,
                state_dir=args.state_dir,
                lines=args.lines,
                follow=not args.no_follow,
            )
        else:
            tail_plan(
                args.plan_dir,
                state_dir=args.state_dir,
                lines=args.lines,
                follow=not args.no_follow,
                show_routine=bool(getattr(args, "all", False)),
            )
    except (plans_errors.PlanError, tail_models.TailError, OSError) as error:
        cli_trace_notes.note_reason(
            "plan-not-found"
            if isinstance(error, plans_errors.PlanNotFoundError)
            else "malformed-plan"
            if isinstance(error, plans_errors.PlanError)
            else "input-error"
            if isinstance(error, tail_models.TailInputError)
            else "tail-error"
            if isinstance(error, tail_models.TailError)
            else "os-error"
        )
        if as_json:
            responses.print_json(
                responses.error_payload(
                    "tail",
                    reason=(
                        "plan-not-found"
                        if isinstance(error, plans_errors.PlanNotFoundError)
                        else "malformed-plan"
                        if isinstance(error, plans_errors.PlanError)
                        else "input-error"
                        if isinstance(error, tail_models.TailInputError)
                        else "tail-error"
                        if isinstance(error, tail_models.TailError)
                        else "os-error"
                    ),
                    error=str(error),
                )
            )
        else:
            print(f"{program_name()} tail: {error}", file=sys.stderr)
        return 1
    return 0
