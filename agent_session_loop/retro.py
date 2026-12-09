"""Mine the persisted run corpus for failure patterns that keep coming back.

``asl retro`` reads every plan state directory under the state root and turns
the evidence earlier runs left behind into named patterns a plan author can act
on before the next run starts:

- ``check``: one verification command (its resolved working directory and
  exact argv, as ``verification_check_started`` recorded them) that fails
  often after implementation, runs long, or has timed out.
- ``pause``: a run pause reason (refined by the preflight repair hint for
  ``not-loop-ready``) that recurs in one repository across plans.
- ``rejection``: a guard that rejected worker turns, other than the
  ``verify-failed`` rejections the ``check`` family already explains.

Each pattern carries a stable id (the same corpus fact always gets the same
id, so an operator decision survives later scans), the counts and run ids that
justify it, a status (``active`` or ``settled`` once the evidence stops
recurring), and the advice a plan author should apply. Nothing here starts a
model or mutates state: the corpus is read, never written.

See :mod:`agent_session_loop.retro_match` for matching patterns against a
prepared plan and :mod:`agent_session_loop.retro_decisions` for the
accept/dismiss record."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import events, metrics_models, session_overview, state
from .retro_models import (
    _NOT_LOOP_READY,
    _TIMEOUT_REASON,
    _VERIFY_FAILED,
    DEFAULT_SINCE_DAYS,
    EXAMPLE_LIMIT,
    FAMILY_PAUSE,
    FAMILY_REJECTION,
    RetroReport,
    _CheckStats,
    _parse,
    _RecurringStats,
)
from .retro_patterns import _check_pattern, _percentile, _recurring_pattern, _sort_key


def _example(plan_state: str, payload: dict[str, Any], **extra: Any) -> dict[str, Any]:
    example = {
        "plan_state": plan_state,
        "run_id": payload.get("run_id"),
        "session": payload.get("session_id") or payload.get("session"),
    }
    example.update({k: v for k, v in extra.items() if v is not None})
    return example


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _plan_repo(check_cwds: Counter[str]) -> str | None:
    """The repository a plan's pauses are charged to: its commonest check cwd."""
    if not check_cwds:
        return None
    return check_cwds.most_common(1)[0][0]


def _scan_plan(
    plan_state_dir: Path,
    *,
    cutoff: datetime,
    checks: dict[tuple[str, tuple[str, ...]], _CheckStats],
    recurring: dict[tuple[str, str, str | None, str | None], _RecurringStats],
) -> bool:
    """Fold one state directory into the accumulators; True when it was active."""
    plan_key = plan_state_dir.name
    records = metrics_models._read_event_records(
        plan_state_dir / events.EVENTS_FILE_NAME
    )
    started: dict[tuple[Any, ...], tuple[str, tuple[str, ...]]] = {}
    by_name: dict[tuple[Any, Any, Any], tuple[str, tuple[str, ...]]] = {}
    check_cwds: Counter[str] = Counter()
    plan_events: list[tuple[str, dict[str, Any], str]] = []
    active = False

    for record in records:
        name = record.get("name")
        raw = record.get("payload")
        payload = raw if isinstance(raw, dict) else {}
        created = _str(record.get("created_at")) or ""
        moment = _parse(created)
        in_window = moment is not None and moment >= cutoff
        identity = (
            payload.get("run_id"),
            payload.get("turn_index"),
            payload.get("session_id"),
            payload.get("check_index"),
        )
        if name == events.VERIFICATION_CHECK_STARTED_EVENT:
            argv = payload.get("argv")
            cwd = _str(payload.get("cwd"))
            if (
                isinstance(argv, list)
                and argv
                and all(isinstance(a, str) for a in argv)
                and cwd is not None
            ):
                started_key: tuple[str, tuple[str, ...]] = (cwd, tuple(argv))
                started[identity] = started_key
                by_name[
                    (
                        payload.get("run_id"),
                        payload.get("session_id"),
                        payload.get("name"),
                    )
                ] = started_key
                check_cwds[cwd] += 1
        elif name == events.VERIFICATION_CHECK_FINISHED_EVENT and in_window:
            finished_key = started.get(identity)
            if finished_key is None:
                continue
            active = True
            stats = checks.get(finished_key)
            if stats is None:
                stats = checks[finished_key] = _CheckStats(
                    cwd=finished_key[0], argv=finished_key[1]
                )
            failed = payload.get("status") == "fail"
            stats.runs += 1
            stats.plans.add(plan_key)
            duration = payload.get("duration_seconds")
            if isinstance(duration, (int, float)) and duration >= 0:
                stats.durations.append(float(duration))
            finished_at = _str(payload.get("finished_at")) or created
            stats.outcomes.append((finished_at, failed))
            if failed:
                stats.failures += 1
                reason = _str(payload.get("failure_reason")) or "unknown"
                stats.reasons[reason] += 1
                if reason == _TIMEOUT_REASON:
                    stats.timeouts += 1
                if len(stats.examples) < EXAMPLE_LIMIT:
                    stats.examples.append(
                        _example(plan_key, payload, failure_reason=reason)
                    )
        elif in_window and name in (events.RUN_PAUSED_EVENT, "turn_rejected"):
            active = True
            plan_events.append((str(name), payload, created))

    for name, payload, created in plan_events:
        repo = _plan_repo(check_cwds)
        if name == events.RUN_PAUSED_EVENT:
            reason = _str(payload.get("reason")) or "unknown"
            raw_details = payload.get("details")
            details = raw_details if isinstance(raw_details, dict) else {}
            if reason == _VERIFY_FAILED:
                if details.get("verification_repair_exhausted") is True:
                    for failure in details.get("failures") or []:
                        if not isinstance(failure, dict):
                            continue
                        exhausted_key = by_name.get(
                            (
                                payload.get("run_id"),
                                details.get("session_id") or details.get("session"),
                                failure.get("name"),
                            )
                        )
                        if exhausted_key is not None and exhausted_key in checks:
                            checks[exhausted_key].repair_exhausted += 1
                continue
            refinements: list[str | None] = [None]
            if reason == _NOT_LOOP_READY:
                hints = [
                    _str(hint.get("check_id"))
                    for hint in details.get("repair_hints") or []
                    if isinstance(hint, dict)
                ]
                refinements = [hint for hint in hints if hint] or [None]
            for detail in dict.fromkeys(refinements):
                _note_recurring(
                    recurring,
                    family=FAMILY_PAUSE,
                    reason=reason,
                    detail=detail,
                    repo=repo,
                    plan_key=plan_key,
                    created=created,
                    payload=details | {"run_id": payload.get("run_id")},
                )
        else:
            reason = _str(payload.get("reason")) or "unknown"
            if reason == _VERIFY_FAILED:
                continue
            _note_recurring(
                recurring,
                family=FAMILY_REJECTION,
                reason=reason,
                detail=_str(payload.get("guard")),
                repo=repo,
                plan_key=plan_key,
                created=created,
                payload=payload,
            )
    return active


def _note_recurring(
    recurring: dict[tuple[str, str, str | None, str | None], _RecurringStats],
    *,
    family: str,
    reason: str,
    detail: str | None,
    repo: str | None,
    plan_key: str,
    created: str,
    payload: dict[str, Any],
) -> None:
    key = (family, reason, detail, repo)
    stats = recurring.get(key)
    if stats is None:
        stats = recurring[key] = _RecurringStats(
            family=family, reason=reason, detail=detail, repo=repo
        )
    stats.occurrences += 1
    stats.plans.add(plan_key)
    stats.times.append(created)
    if len(stats.examples) < EXAMPLE_LIMIT:
        stats.examples.append(_example(plan_key, payload))


def collect_retro(
    *,
    state_dir: str | Path | None = None,
    since_days: int = DEFAULT_SINCE_DAYS,
    now: datetime | None = None,
) -> RetroReport:
    """Scan the state corpus and return every pattern it supports."""
    if since_days <= 0:
        raise ValueError("--since-days must be a positive integer")
    state_root = state.state_root(state_dir)
    now = now or datetime.now(UTC)
    try:
        cutoff = now - timedelta(days=since_days)
    except OverflowError:
        cutoff = datetime.min.replace(tzinfo=UTC)
    checks: dict[tuple[str, tuple[str, ...]], _CheckStats] = {}
    recurring: dict[tuple[str, str, str | None, str | None], _RecurringStats] = {}
    scanned = 0
    active = 0
    for plan_state_dir in sorted(session_overview._iter_state_plan_dirs(state_root)):
        scanned += 1
        events_path = plan_state_dir / events.EVENTS_FILE_NAME
        try:
            modified = datetime.fromtimestamp(events_path.stat().st_mtime, UTC)
        except OSError:
            continue
        if modified < cutoff:
            continue
        if _scan_plan(
            plan_state_dir, cutoff=cutoff, checks=checks, recurring=recurring
        ):
            active += 1

    patterns: list[dict[str, Any]] = []
    for check_stats in checks.values():
        pattern = _check_pattern(check_stats)
        if pattern is not None:
            patterns.append(pattern)
    for recurring_stats in recurring.values():
        pattern = _recurring_pattern(recurring_stats, now)
        if pattern is not None:
            patterns.append(pattern)
    patterns.sort(key=_sort_key)
    return RetroReport(
        state_root=str(state_root),
        since_days=since_days,
        window_start=cutoff.isoformat(),
        generated_at=now.isoformat(),
        state_dirs_scanned=scanned,
        state_dirs_active=active,
        checks_observed=len(checks),
        patterns=tuple(patterns),
        check_durations={
            key: (
                stats.runs,
                _percentile(stats.durations, 0.9) or 0.0,
                max(stats.durations),
            )
            for key, stats in checks.items()
            if stats.durations
        },
    )
