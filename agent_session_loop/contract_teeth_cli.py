"""The ``asl contract-teeth`` subcommand: does a Verify recipe catch absent work?

See :mod:`agent_session_loop.contract_teeth` for the method. This module owns
argument handling, session selection and the text and JSON reports.

With ``--session``, one session is checked and every setup problem is an error.
Without it, every session that has a completion contract and a recorded commit
range is checked; sessions lacking either are listed under ``skipped`` rather
than failing the command, so the sweep can run straight after ``asl run``.

Exit status: ``0`` when every checked recipe bites, ``1`` otherwise (a
toothless or inconclusive recipe, or an error).
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from . import (
    cli_trace_notes,
    plans_errors,
    plans_session_ids,
    plans_snapshot,
    responses,
    state_locks,
)
from .cli_defaults import program_name
from .contract_teeth import check_teeth
from .contract_teeth_models import (
    VERDICT_BITES,
    VERDICT_INCONCLUSIVE,
    VERDICT_TOOTHLESS,
    TeethError,
    TeethResult,
)
from .contract_teeth_ranges import (
    parse_revision_overrides,
    plan_event_records,
    resolve_ranges,
)
from .contracts import read_completion_contract
from .verification_models import (
    VerificationContext,
    require_verification_root,
    verification_context_from_plan,
)

COMMAND = "contract-teeth"

_VERDICT_RANK = {VERDICT_BITES: 0, VERDICT_INCONCLUSIVE: 1, VERDICT_TOOTHLESS: 2}


def _emit_error(
    *,
    want_json: bool,
    reason: str,
    error: str,
    plan_dir: str,
    session: str | None,
    extra: dict[str, Any] | None = None,
) -> int:
    cli_trace_notes.note_reason(reason)
    if want_json:
        fields: dict[str, Any] = {"plan_dir": plan_dir, "session": session}
        if extra:
            fields.update(extra)
        responses.print_json(
            responses.error_payload(
                COMMAND, reason=reason, error=error, paused=False, **fields
            )
        )
    else:
        print(f"{program_name()} {COMMAND}: {error}", file=sys.stderr)
    return 1


def _short(revision: str) -> str:
    return revision[:12]


def _print_result(result: TeethResult) -> None:
    print(f"Session {result.session_id}: {result.verdict}")
    for entry in result.ranges:
        if not entry.changed and entry.before_source == "unchanged":
            continue
        label = f"{entry.alias}: " if entry.alias else ""
        print(
            f"  range: {label}{_short(entry.before)}..{_short(entry.after)} "
            f"({entry.before_source}/{entry.after_source})"
        )
    for gate in result.gates:
        repository = f"{gate.repo}:" if gate.repo else ""
        before = gate.before or "not run"
        print(
            f"  [{gate.teeth.upper():8}] {repository}{gate.kind} {gate.name}: "
            f"after {gate.after}, before {before}"
        )
    for note in result.notes:
        print(f"  note: {note}")
    if result.scratch_dir:
        print(f"  worktrees kept in {result.scratch_dir}")


def _selected_sessions(
    plan_dir: str, raw_session: str | None
) -> tuple[list[str], bool]:
    """Return the session ids to check and whether one was named explicitly."""
    snapshot = plans_snapshot.inspect_plan(plan_dir)
    known = [status.id for status in snapshot.sessions]
    if raw_session is None:
        return known, False
    session_id = plans_session_ids.parse_session_id(raw_session).value
    if session_id not in known:
        raise TeethError(
            "invalid-session", f"session {session_id} is not present in {plan_dir}"
        )
    return [session_id], True


def contract_teeth_from_args(args: argparse.Namespace) -> int:
    """Run the ``contract-teeth`` subcommand from CLI arguments."""
    plan_dir = str(args.plan_dir)
    raw_session = args.session
    want_json = bool(args.json)
    base_values = args.base or []
    after_values = args.after or []

    refusal = plans_errors.empty_plan_argument_refusal(args.plan_dir)
    if refusal is not None:
        return _emit_error(
            want_json=want_json,
            reason="input-error",
            error=refusal,
            plan_dir=plan_dir,
            session=raw_session,
        )
    try:
        plans_snapshot.require_plan_directory(plan_dir)
    except plans_errors.PlanError as error:
        return _emit_error(
            want_json=want_json,
            reason=(
                "plan-not-found"
                if isinstance(error, plans_errors.PlanNotFoundError)
                else "malformed-plan"
            ),
            error=str(error),
            plan_dir=plan_dir,
            session=raw_session,
        )
    if (base_values or after_values) and raw_session is None:
        return _emit_error(
            want_json=want_json,
            reason="input-error",
            error="--base and --after apply to one session; name it with --session",
            plan_dir=plan_dir,
            session=None,
        )

    try:
        session_ids, explicit = _selected_sessions(plan_dir, raw_session)
    except (plans_errors.PlanError, ValueError) as error:
        if isinstance(error, TeethError):
            reason = error.reason
        elif isinstance(error, plans_errors.PlanError):
            reason = "malformed-plan"
        else:
            reason = "invalid-session"
        return _emit_error(
            want_json=want_json,
            reason=reason,
            error=str(error),
            plan_dir=plan_dir,
            session=raw_session,
        )

    try:
        require_verification_root(args.cwd)
        context: VerificationContext = verification_context_from_plan(
            plan_dir, args.cwd
        )
    except (plans_errors.PlanError, OSError) as error:
        return _emit_error(
            want_json=want_json,
            reason="cwd-error",
            error=str(error),
            plan_dir=plan_dir,
            session=raw_session,
        )

    registered = context.workspace is not None
    try:
        base_overrides = parse_revision_overrides(
            base_values, option="--base", registered=registered
        )
        after_overrides = parse_revision_overrides(
            after_values, option="--after", registered=registered
        )
    except TeethError as error:
        return _emit_error(
            want_json=want_json,
            reason=error.reason,
            error=str(error),
            plan_dir=plan_dir,
            session=raw_session,
        )

    # A live run's write guard watches linked worktrees of the repositories it
    # may write, so scratch checkouts made under it would read as its own work.
    lock = state_locks.inspect_lock_info(plan_dir, args.state_dir)
    if lock is not None and lock.active:
        return _emit_error(
            want_json=want_json,
            reason="run-active",
            error=(
                "a run holds this plan's lock; check its recipes once the run "
                "stops, because scratch worktrees would show up in its write guard"
            ),
            plan_dir=plan_dir,
            session=raw_session,
            extra={"lock_pid": lock.pid},
        )

    event_records = plan_event_records(plan_dir, args.state_dir)
    results: list[TeethResult] = []
    skipped: list[dict[str, str]] = []
    for session_id in session_ids:
        parsed = plans_session_ids.parse_session_id(session_id)
        try:
            contract = read_completion_contract(plan_dir, parsed)
            if contract is None:
                raise TeethError(
                    "no-contract",
                    f"session {session_id} has no Completion Contract section",
                )
            ranges, offset = resolve_ranges(
                session_id=session_id,
                context=context,
                event_records=event_records,
                base_overrides=base_overrides,
                after_overrides=after_overrides,
            )
            if not want_json:
                print(f"Checking session {session_id}...", file=sys.stderr)
            results.append(
                check_teeth(
                    contract,
                    plan_dir=plan_dir,
                    context=context,
                    ranges=ranges,
                    offset=offset,
                    keep_worktrees=bool(args.keep_worktrees),
                )
            )
        except plans_errors.PlanError as error:
            reason = (
                error.reason if isinstance(error, TeethError) else "malformed-contract"
            )
            if explicit:
                return _emit_error(
                    want_json=want_json,
                    reason=reason,
                    error=str(error),
                    plan_dir=plan_dir,
                    session=session_id,
                )
            skipped.append(
                {"session": session_id, "reason": reason, "detail": str(error)}
            )

    if not results:
        return _emit_error(
            want_json=want_json,
            reason="nothing-to-check",
            error=(
                "no session has both a completion contract and a recorded commit "
                "range; name one with --session and pass --base"
            ),
            plan_dir=plan_dir,
            session=None,
            extra={"skipped": skipped},
        )

    worst = max((result.verdict for result in results), key=_VERDICT_RANK.__getitem__)
    counts = {
        verdict: sum(result.verdict == verdict for result in results)
        for verdict in (VERDICT_BITES, VERDICT_TOOTHLESS, VERDICT_INCONCLUSIVE)
    }
    fields: dict[str, Any] = {
        "plan_dir": plan_dir,
        "cwd": str(context.root),
        "verdict": worst,
        "counts": counts,
        "sessions": [result.payload() for result in results],
        "skipped": skipped,
    }
    if want_json:
        if worst == VERDICT_BITES:
            responses.print_json(
                responses.success_payload(COMMAND, reason=VERDICT_BITES, **fields)
            )
        else:
            cli_trace_notes.note_reason(worst)
            weak = [r.session_id for r in results if r.verdict != VERDICT_BITES]
            responses.print_json(
                responses.error_payload(
                    COMMAND,
                    reason=worst,
                    error=(
                        f"{len(weak)} of {len(results)} recipe(s) did not prove "
                        f"they catch missing work (sessions {', '.join(weak)})"
                    ),
                    paused=False,
                    **fields,
                )
            )
    else:
        print(f"Plan: {plan_dir}")
        for result in results:
            _print_result(result)
        for entry in skipped:
            print(f"Session {entry['session']}: skipped ({entry['reason']})")
        summary = ", ".join(
            f"{count} {name}" for name, count in counts.items() if count
        )
        print(f"Teeth: {worst} ({summary})")
        if worst != VERDICT_BITES:
            cli_trace_notes.note_reason(worst)
    return 0 if worst == VERDICT_BITES else 1
