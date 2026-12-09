"""Turn aggregated retro statistics into named, advised patterns.

See :mod:`agent_session_loop.retro` for the scan that builds the statistics."""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from typing import Any

from .retro_models import (
    _PAUSE_ADVICE,
    _REJECTION_ADVICE,
    CHECK_MIN_FAILURE_RATE,
    CHECK_MIN_FAILURES,
    CHECK_MIN_RUNS,
    FAMILY_CHECK,
    FAMILY_PAUSE,
    RECURRING_MIN_OCCURRENCES,
    RECURRING_MIN_PLANS,
    SETTLE_PASS_STREAK,
    SETTLE_QUIET_DAYS,
    SIGNAL_FAILS_OFTEN,
    SIGNAL_REPAIR_EXHAUSTED,
    SIGNAL_SLOW,
    SIGNAL_TIMED_OUT,
    SLOW_MEDIAN_SECONDS,
    SLOW_MIN_RUNS,
    STATUS_ACTIVE,
    STATUS_SETTLED,
    _CheckStats,
    _parse,
    _RecurringStats,
    check_key,
    display_command,
    pattern_id,
)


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
