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

import hashlib
import json
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import events, metrics_models, session_overview, state

#: Default history window. Long enough to see a check across several plans,
#: short enough that a pattern fixed months ago does not keep resurfacing.
DEFAULT_SINCE_DAYS = 90

#: A check needs this many finished runs before any signal is judged.
CHECK_MIN_RUNS = 4
#: ``fails-often``: at least this many failures ...
CHECK_MIN_FAILURES = 3
#: ... making up at least this share of the check's runs.
CHECK_MIN_FAILURE_RATE = 0.2
#: ``slow``: median duration at or above this many seconds over
#: :data:`SLOW_MIN_RUNS` runs.
SLOW_MEDIAN_SECONDS = 600.0
SLOW_MIN_RUNS = 3
#: A check pattern settles once its most recent runs all passed.
SETTLE_PASS_STREAK = 3

#: A pause or rejection needs this many occurrences across this many plans.
RECURRING_MIN_OCCURRENCES = 3
RECURRING_MIN_PLANS = 2
#: A pause or rejection pattern settles after this many quiet days.
SETTLE_QUIET_DAYS = 21

#: Examples kept per pattern; the counts always cover every occurrence.
EXAMPLE_LIMIT = 5

FAMILY_CHECK = "check"
FAMILY_PAUSE = "pause"
FAMILY_REJECTION = "rejection"
FAMILIES = (FAMILY_CHECK, FAMILY_PAUSE, FAMILY_REJECTION)

STATUS_ACTIVE = "active"
STATUS_SETTLED = "settled"

SIGNAL_FAILS_OFTEN = "fails-often"
SIGNAL_SLOW = "slow"
SIGNAL_TIMED_OUT = "timed-out"
SIGNAL_REPAIR_EXHAUSTED = "repair-exhausted"

_TIMEOUT_REASON = "command-timeout"
_VERIFY_FAILED = "verify-failed"
_NOT_LOOP_READY = "not-loop-ready"

#: Advice per pause reason, refined by preflight ``check_id`` where the hint
#: says more than the reason does. Keys absent here fall back to a generic
#: sentence that points at the recorded pause details.
_PAUSE_ADVICE: dict[str, str] = {
    "not-loop-ready:env-git.dirty-worktree": (
        "Commit or stash the repository before `asl run` with a commit mode; "
        "the run refuses to start on a dirty tree."
    ),
    "not-loop-ready:manifest-readiness.state-not-loop-ready": (
        "Finish preparation (`asl prepare --resume PLAN_DIR`) and launch only "
        "once `asl preflight PLAN_DIR` is green."
    ),
    "not-loop-ready:baseline-stale.refresh": (
        "Refresh the baseline (`asl baseline PLAN_DIR`) right before launching "
        "when the repository moved since preparation."
    ),
    "not-loop-ready:baseline-missing.refresh": (
        "Record a baseline (`asl baseline PLAN_DIR`) before launching."
    ),
    "not-loop-ready:baseline-unexpected.fix": (
        "A check's baseline result differed from its declared "
        "`baseline_expectation`; fix the expectation or the check before "
        "launching."
    ),
    "not-loop-ready": (
        "Run `asl preflight PLAN_DIR` and clear every red finding before launching."
    ),
    "blocked": (
        "Workers in this repository stopped as blocked: give each session the "
        "prerequisites, credentials and decisions it needs in the plan text "
        "instead of leaving them to a mid-run question."
    ),
    "workspace-write-guard-unavailable": (
        "The write guard could not capture repository evidence: launch from "
        "the repository the plan registers, with every registered repository "
        "present and readable, and authorize intended external writes with "
        "`--external-write-root`."
    ),
    "commit-preflight": (
        "Leave the repository clean of unrelated edits before a commit-mode "
        "run; commit preflight refuses dirt it cannot attribute to the run."
    ),
    "repository-registry-required": (
        "Declare a `## Repositories` registry (`asl register-repositories "
        "PLAN_DIR`) for plans that reach more than one repository."
    ),
    "required-checks-incomplete": (
        "Give every review-required check a Verify recipe the run can finish "
        "inside its timeout."
    ),
    "no-status-change": (
        "Workers ended turns without updating the session status: keep each "
        "session small enough to finish in one turn and make `Done when` "
        "concrete."
    ),
    "conversation-recovery-required": (
        "Resume with the workspace and harness the conversation was recorded "
        "under, or plan for `--fresh-conversation`."
    ),
}

_REJECTION_ADVICE: dict[str, str] = {
    "workspace-write-guard-unavailable": _PAUSE_ADVICE[
        "workspace-write-guard-unavailable"
    ],
    "no-status-change": _PAUSE_ADVICE["no-status-change"],
    "workspace-write-scope-violation": (
        "Workers wrote outside the session's declared write scope: widen the "
        "scope to every path the session must touch, or split the session."
    ),
    "review-mutated-worktree": (
        "A review turn edited the worktree: keep review sessions read-only "
        "and route fixes through repair sessions."
    ),
}


@dataclass
class _CheckStats:
    cwd: str
    argv: tuple[str, ...]
    runs: int = 0
    failures: int = 0
    timeouts: int = 0
    repair_exhausted: int = 0
    durations: list[float] = field(default_factory=list)
    reasons: Counter[str] = field(default_factory=Counter)
    plans: set[str] = field(default_factory=set)
    outcomes: list[tuple[str, bool]] = field(default_factory=list)
    examples: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class _RecurringStats:
    family: str
    reason: str
    detail: str | None
    repo: str | None
    occurrences: int = 0
    plans: set[str] = field(default_factory=set)
    times: list[str] = field(default_factory=list)
    examples: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class RetroReport:
    """Every pattern the corpus supports, plus what was scanned."""

    state_root: str
    since_days: int
    window_start: str
    generated_at: str
    state_dirs_scanned: int
    state_dirs_active: int
    checks_observed: int
    patterns: tuple[dict[str, Any], ...]
    #: Duration history of every observed command check, keyed by
    #: ``(cwd, argv)``: ``(runs, p90_seconds, max_seconds)``. Matching uses it
    #: to flag a timeout below what the command has needed before, even for a
    #: check that never earned a pattern. Not part of the JSON report.
    check_durations: dict[tuple[str, tuple[str, ...]], tuple[int, float, float]] = (
        field(default_factory=dict)
    )

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-ready report."""
        return {
            "state_root": self.state_root,
            "since_days": self.since_days,
            "window_start": self.window_start,
            "generated_at": self.generated_at,
            "state_dirs_scanned": self.state_dirs_scanned,
            "state_dirs_active": self.state_dirs_active,
            "checks_observed": self.checks_observed,
            "pattern_count": len(self.patterns),
            "patterns": list(self.patterns),
        }


def pattern_id(family: str, key: dict[str, Any]) -> str:
    """Return the stable id for a pattern: family plus a digest of its key."""
    digest = hashlib.sha256(
        json.dumps([family, key], sort_keys=True).encode("utf-8")
    ).hexdigest()
    return f"{family}-{digest[:10]}"


def check_key(cwd: str, argv: tuple[str, ...] | list[str]) -> dict[str, Any]:
    """The identity a check pattern is keyed on: resolved cwd and exact argv."""
    return {"cwd": cwd, "argv": list(argv)}


def display_command(argv: tuple[str, ...] | list[str], limit: int = 100) -> str:
    """One line of argv for humans, newlines folded and long scripts cut."""
    text = " ".join(argv).replace("\n", "⏎")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _example(plan_state: str, payload: dict[str, Any], **extra: Any) -> dict[str, Any]:
    example = {
        "plan_state": plan_state,
        "run_id": payload.get("run_id"),
        "session": payload.get("session_id") or payload.get("session"),
    }
    example.update({k: v for k, v in extra.items() if v is not None})
    return example


def _parse(value: Any) -> datetime | None:
    return metrics_models._parse_timestamp(value)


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


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def _check_pattern(stats: _CheckStats) -> dict[str, Any] | None:
    signals: list[str] = []
    failure_rate = stats.failures / stats.runs if stats.runs else 0.0
    median = statistics.median(stats.durations) if stats.durations else None
    if (
        stats.runs >= CHECK_MIN_RUNS
        and stats.failures >= CHECK_MIN_FAILURES
        and failure_rate >= CHECK_MIN_FAILURE_RATE
    ):
        signals.append(SIGNAL_FAILS_OFTEN)
    if (
        median is not None
        and len(stats.durations) >= SLOW_MIN_RUNS
        and median >= SLOW_MEDIAN_SECONDS
    ):
        signals.append(SIGNAL_SLOW)
    if stats.timeouts:
        signals.append(SIGNAL_TIMED_OUT)
    if stats.repair_exhausted:
        signals.append(SIGNAL_REPAIR_EXHAUSTED)
    if not signals:
        return None

    ordered = sorted(stats.outcomes)
    recent = ordered[-SETTLE_PASS_STREAK:]
    settled = (
        len(ordered) > SETTLE_PASS_STREAK
        and any(failed for _, failed in ordered)
        and not any(failed for _, failed in recent)
        and signals != [SIGNAL_SLOW]
    )
    last_failure = max((at for at, failed in ordered if failed), default=None)
    p90 = _percentile(stats.durations, 0.9)
    key = check_key(stats.cwd, stats.argv)
    command = display_command(stats.argv)
    advice: list[str] = []
    if SIGNAL_FAILS_OFTEN in signals or SIGNAL_REPAIR_EXHAUSTED in signals:
        advice.append(
            f"Tell the implementing session to run `{command}` itself and fix "
            "what it reports before writing its handoff; the gate failed after "
            f"{stats.failures} of {stats.runs} past turns."
        )
        advice.append(
            "Add an `on_failure_of` diagnostic check that captures the failing "
            "output, so a repair turn starts from the cause instead of rerunning "
            "the gate blind."
        )
    if SIGNAL_SLOW in signals:
        advice.append(
            "Keep this gate for the final session (or a dedicated verification "
            "session) and give earlier sessions a narrower, faster check; its "
            f"median run is {_minutes(median)}."
        )
    if SIGNAL_TIMED_OUT in signals:
        advice.append(
            f"Set `timeout_seconds` above the observed p90 ({_minutes(p90)}) "
            f"with headroom; it timed out {stats.timeouts} time(s)."
        )
    return {
        "id": pattern_id(FAMILY_CHECK, key),
        "family": FAMILY_CHECK,
        "key": key,
        "title": f"`{command}` " + _signal_phrase(signals),
        "signals": signals,
        "status": STATUS_SETTLED if settled else STATUS_ACTIVE,
        "repo": stats.cwd,
        "evidence": {
            "runs": stats.runs,
            "failures": stats.failures,
            "failure_rate": round(failure_rate, 3),
            "timeouts": stats.timeouts,
            "repair_exhausted": stats.repair_exhausted,
            "failure_reasons": dict(sorted(stats.reasons.items())),
            "plans": len(stats.plans),
            "median_seconds": round(median, 1) if median is not None else None,
            "p90_seconds": round(p90, 1) if p90 is not None else None,
            "max_seconds": round(max(stats.durations), 1) if stats.durations else None,
            "first_seen": ordered[0][0] if ordered else None,
            "last_seen": ordered[-1][0] if ordered else None,
            "last_failure": last_failure,
        },
        "advice": advice,
        "examples": stats.examples,
    }


def _recurring_pattern(stats: _RecurringStats, now: datetime) -> dict[str, Any] | None:
    if (
        stats.occurrences < RECURRING_MIN_OCCURRENCES
        or len(stats.plans) < RECURRING_MIN_PLANS
    ):
        return None
    times = sorted(t for t in stats.times if t)
    last = _parse(times[-1]) if times else None
    settled = last is not None and now - last > timedelta(days=SETTLE_QUIET_DAYS)
    key = {"reason": stats.reason, "detail": stats.detail, "repo": stats.repo}
    label = stats.reason if stats.detail is None else f"{stats.reason} ({stats.detail})"
    if stats.family == FAMILY_PAUSE:
        advice_text = _PAUSE_ADVICE.get(
            f"{stats.reason}:{stats.detail}"
        ) or _PAUSE_ADVICE.get(stats.reason)
        title = f"runs paused with {label}"
    else:
        advice_text = _REJECTION_ADVICE.get(stats.reason)
        title = f"turns rejected with {label}"
    advice = [
        advice_text
        or (
            "Read the pause details of the example runs (`asl status PLAN_DIR "
            "--json`) and fix the cause in the plan before the next launch."
        )
    ]
    return {
        "id": pattern_id(stats.family, key),
        "family": stats.family,
        "key": key,
        "title": title + f" {stats.occurrences} times across {len(stats.plans)} plans",
        "signals": [stats.reason],
        "status": STATUS_SETTLED if settled else STATUS_ACTIVE,
        "repo": stats.repo,
        "evidence": {
            "occurrences": stats.occurrences,
            "plans": len(stats.plans),
            "first_seen": times[0] if times else None,
            "last_seen": times[-1] if times else None,
        },
        "advice": advice,
        "examples": stats.examples,
    }


def _minutes(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 90:
        return f"{seconds:.0f}s"
    return f"{seconds / 60:.0f} min"


def _signal_phrase(signals: list[str]) -> str:
    words = {
        SIGNAL_FAILS_OFTEN: "fails often",
        SIGNAL_SLOW: "runs long",
        SIGNAL_TIMED_OUT: "has timed out",
        SIGNAL_REPAIR_EXHAUSTED: "exhausted its repair budget",
    }
    phrases = [words[s] for s in signals]
    if len(phrases) == 1:
        return phrases[0]
    return ", ".join(phrases[:-1]) + " and " + phrases[-1]


def _sort_key(pattern: dict[str, Any]) -> tuple[Any, ...]:
    evidence = pattern["evidence"]
    weight = evidence.get("failures", evidence.get("occurrences", 0)) or 0
    return (
        pattern["status"] != STATUS_ACTIVE,
        -weight,
        -(evidence.get("median_seconds") or 0),
        pattern["id"],
    )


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
