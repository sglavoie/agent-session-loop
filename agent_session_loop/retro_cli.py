"""The ``asl retro`` command family.

- ``asl retro``: list the patterns the run corpus supports, with evidence.
- ``asl retro check PLAN``: the patterns and timeout risks that apply to one
  plan's pending sessions, for a plan author to address before launch.
- ``asl retro accept|dismiss PATTERN_ID``: record the operator's verdict;
  ``asl retro forget PATTERN_ID`` clears it.

Every subcommand is read-only over the corpus; only the decision subcommands
write, and only ``<state root>/retro/decisions.json``."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from . import (
    cli_common,
    cli_trace_notes,
    plans_errors,
    responses,
    retro,
    retro_decisions,
    retro_match,
    retro_models,
    retro_patterns,
)
from .cli_defaults import program_name
from .cli_parser_support import POSITIVE_INTEGER, flag_refusal


def _fail(args: argparse.Namespace, command: str, reason: str, error: str) -> int:
    cli_trace_notes.note_reason(reason)
    if getattr(args, "json", False):
        responses.print_json(
            responses.error_payload(command, reason=reason, error=error, paused=False)
        )
    else:
        print(f"{program_name()} {command}: {error}", file=sys.stderr)
    return 1


def _since_days(args: argparse.Namespace) -> int:
    value = getattr(args, "since_days", retro_models.DEFAULT_SINCE_DAYS)
    if value <= 0:
        raise ValueError(flag_refusal("--since-days", POSITIVE_INTEGER, value))
    return int(value)


def _collect(
    args: argparse.Namespace, command: str
) -> tuple[retro_models.RetroReport, dict[str, retro_decisions.Decision]] | int:
    try:
        since_days = _since_days(args)
    except ValueError as error:
        return _fail(args, command, "input-error", str(error))
    state_dir = getattr(args, "state_dir", None)
    try:
        report = retro.collect_retro(state_dir=state_dir, since_days=since_days)
        decisions = retro_decisions.load_decisions(state_dir)
    except retro_decisions.DecisionsError as error:
        return _fail(args, command, "decisions-error", str(error))
    except OSError as error:
        return _fail(args, command, "os-error", str(error))
    return report, decisions


def _decorate(
    pattern: dict[str, Any], decisions: dict[str, retro_decisions.Decision]
) -> dict[str, Any]:
    decision = decisions.get(pattern["id"])
    return pattern | {
        "decision": decision.decision if decision is not None else None,
        "decision_note": decision.note if decision is not None else None,
    }


# ---------------------------------------------------------------- asl retro


def retro_from_args(args: argparse.Namespace) -> int:
    """CLI handler for ``asl retro``: list the corpus's patterns."""
    collected = _collect(args, "retro")
    if isinstance(collected, int):
        return collected
    report, decisions = collected
    include_all = bool(getattr(args, "all", False))
    family = getattr(args, "family", None)
    shown: list[dict[str, Any]] = []
    hidden = {retro_models.STATUS_SETTLED: 0, retro_decisions.DECISION_DISMISSED: 0}
    for pattern in report.patterns:
        if family and pattern["family"] != family:
            continue
        decorated = _decorate(pattern, decisions)
        if not include_all:
            if decorated["decision"] == retro_decisions.DECISION_DISMISSED:
                hidden[retro_decisions.DECISION_DISMISSED] += 1
                continue
            if pattern["status"] == retro_models.STATUS_SETTLED:
                hidden[retro_models.STATUS_SETTLED] += 1
                continue
        shown.append(decorated)

    if getattr(args, "json", False):
        payload = report.to_dict() | {
            "patterns": shown,
            "pattern_count": len(shown),
            "hidden": hidden,
            "decisions_path": str(
                retro_decisions.decisions_path(getattr(args, "state_dir", None))
            ),
        }
        responses.print_json(responses.success_payload("retro", **payload))
        return 0

    print(
        f"Run history: {report.state_dirs_active} plan state dir(s) with activity "
        f"in the last {report.since_days} days "
        f"({report.state_dirs_scanned} scanned, {report.checks_observed} "
        "verification commands observed)"
    )
    if not shown:
        print("No recurring patterns.")
    for pattern in shown:
        _print_pattern(pattern)
    _print_hidden(hidden)
    if shown:
        print()
        print(
            f"Next: `{program_name()} retro check PLAN_DIR` before launching a "
            f"plan; `{program_name()} retro accept|dismiss ID` to keep or "
            "silence a pattern."
        )
    return 0


def _print_pattern(pattern: dict[str, Any]) -> None:
    decision = pattern.get("decision")
    marker = {
        retro_decisions.DECISION_ACCEPTED: "ACCEPTED",
        retro_decisions.DECISION_DISMISSED: "DISMISSED",
    }.get(decision or "", "CANDIDATE")
    if pattern["status"] == retro_models.STATUS_SETTLED:
        marker += ", settled"
    print()
    print(f"[{marker}] {pattern['id']}  {pattern['title']}")
    if pattern.get("repo"):
        print(f"  where: {pattern['repo']}")
    print(f"  evidence: {_evidence_line(pattern)}")
    for line in pattern["advice"]:
        print(f"  advice: {line}")
    examples = pattern.get("examples") or []
    if examples:
        runs = ", ".join(
            f"{e.get('run_id')}"
            + (f" session {e['session']}" if e.get("session") else "")
            for e in examples[:3]
        )
        print(f"  e.g.: {runs}")
    if pattern.get("decision_note"):
        print(f"  note: {pattern['decision_note']}")


def _evidence_line(pattern: dict[str, Any]) -> str:
    evidence = pattern["evidence"]
    if pattern["family"] == retro_models.FAMILY_CHECK:
        parts = [
            f"failed {evidence['failures']}/{evidence['runs']} runs "
            f"across {evidence['plans']} plan(s)"
        ]
        if evidence.get("median_seconds") is not None:
            parts.append(
                f"median {retro_patterns._minutes(evidence['median_seconds'])}, "
                f"p90 {retro_patterns._minutes(evidence['p90_seconds'])}"
            )
        if evidence.get("timeouts"):
            parts.append(f"{evidence['timeouts']} timeout(s)")
        if evidence.get("repair_exhausted"):
            parts.append(f"repair exhausted {evidence['repair_exhausted']}x")
        parts.append(f"last seen {str(evidence.get('last_seen'))[:10]}")
        return "; ".join(parts)
    return (
        f"{evidence['occurrences']} occurrence(s) across {evidence['plans']} "
        f"plan(s); last seen {str(evidence.get('last_seen'))[:10]}"
    )


def _print_hidden(hidden: dict[str, int]) -> None:
    parts = [f"{count} {label}" for label, count in hidden.items() if count]
    if parts:
        print()
        print(f"Hidden: {', '.join(parts)} (pass --all to show them).")


# ---------------------------------------------------------- asl retro check


def retro_check_from_args(args: argparse.Namespace) -> int:
    """CLI handler for ``asl retro check PLAN``."""
    if not cli_common.resolve_plan_dir_argument(
        args, command_name="retro check", text_label="retro check"
    ):
        return 1
    collected = _collect(args, "retro check")
    if isinstance(collected, int):
        return collected
    report, decisions = collected
    try:
        matched = retro_match.match_plan(
            args.plan_dir,
            args.cwd,
            report,
            decisions,
            include_all=bool(getattr(args, "all", False)),
        )
    except plans_errors.PlanError as error:
        return _fail(
            args,
            "retro check",
            plans_errors.plan_error_reason(error, "plan-error"),
            str(error),
        )
    except OSError as error:
        return _fail(args, "retro check", "os-error", str(error))

    if getattr(args, "json", False):
        responses.print_json(
            responses.success_payload(
                "retro check",
                since_days=report.since_days,
                **matched.to_dict(),
            )
        )
        return 0

    print(f"Plan: {matched.plan_dir}")
    print(
        f"Pending sessions: {len(matched.sessions_considered)}; command checks: "
        f"{matched.command_checks}; history window: {report.since_days} days"
    )
    if not matched.matches and not matched.timeout_risks:
        print("No run-history pattern applies to this plan.")
    for risk in matched.timeout_risks:
        print()
        print(
            f"[WARNING] timeout risk: session {risk['session']} check "
            f"{risk['name']} (`{risk['command']}`)"
        )
        print(f"  advice: {risk['advice']}")
    for match in matched.matches:
        print()
        label = match["tier"].upper()
        print(f"[{label}] {match['pattern_id']}  {match['title']}")
        if match["sessions"]:
            how = "" if match["match"] == retro_match.MATCH_EXACT else " (similar)"
            print(f"  sessions: {', '.join(match['sessions'])}{how}")
        else:
            print("  applies to: this plan's repository")
        print(f"  evidence: {_evidence_line(match)}")
        for line in match["advice"]:
            print(f"  advice: {line}")
        if match.get("decision_note"):
            print(f"  note: {match['decision_note']}")
    hidden = {k: v for k, v in matched.hidden.items() if v}
    _print_hidden(hidden)
    print()
    print(
        f"Summary: {matched.warning_count} warning(s), "
        f"{matched.candidate_count} candidate(s)."
    )
    return 0


# ------------------------------------------- asl retro accept|dismiss|forget


def retro_decide_from_args(args: argparse.Namespace) -> int:
    """CLI handler for ``asl retro accept|dismiss|forget PATTERN_ID``."""
    action = str(args.retro_command)
    command = f"retro {action}"
    decision = {
        "accept": retro_decisions.DECISION_ACCEPTED,
        "dismiss": retro_decisions.DECISION_DISMISSED,
        "forget": None,
    }[action]
    pattern_id = str(args.pattern_id).strip()
    state_dir = getattr(args, "state_dir", None)
    title: str | None = None
    if decision is not None:
        collected = _collect(args, command)
        if isinstance(collected, int):
            return collected
        report, _decisions = collected
        known = {pattern["id"]: pattern for pattern in report.patterns}
        if pattern_id not in known:
            return _fail(
                args,
                command,
                "unknown-pattern",
                f"no pattern {pattern_id!r} in the last {report.since_days} days "
                f"of run history (see `{program_name()} retro --all`)",
            )
        title = known[pattern_id]["title"]
    try:
        recorded = retro_decisions.record_decision(
            pattern_id,
            decision,
            note=getattr(args, "note", None),
            title=title,
            state_dir=state_dir,
        )
    except retro_decisions.DecisionsError as error:
        return _fail(args, command, "decisions-error", str(error))
    path = retro_decisions.decisions_path(state_dir)
    if getattr(args, "json", False):
        responses.print_json(
            responses.success_payload(
                command,
                pattern_id=pattern_id,
                decision=recorded.to_dict() if recorded is not None else None,
                decisions_path=str(path),
            )
        )
        return 0
    if recorded is None:
        print(f"Cleared the decision for {pattern_id}.")
    else:
        print(f"Recorded {recorded.decision}: {pattern_id}  {title}")
    print(f"Decisions file: {path}")
    return 0
