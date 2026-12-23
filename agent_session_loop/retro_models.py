"""Constants, advice text and record types shared by the retro scan and patterns.

See :mod:`agent_session_loop.retro` for the corpus scan."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import metrics_models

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
        "Read the last review first (`asl review-verdict PLAN`): repairs may "
        "have run out with a finding still open. Otherwise give every "
        "review-required check a Verify recipe the run can finish inside its "
        "timeout."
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


def _parse(value: Any) -> datetime | None:
    return metrics_models._parse_timestamp(value)
