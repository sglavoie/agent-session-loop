"""Match ``asl retro`` patterns against one split plan before it runs.

A plan's pending sessions are read through their completion contracts:

- each command check is resolved exactly as ``asl verify`` resolves it (same
  working directory, same argv), so a ``check`` pattern matches ``exact`` when
  the corpus saw that very command there, and ``similar`` when one argv is a
  prefix of the other in the same directory (``pnpm test:e2e`` and
  ``pnpm test:e2e -- --grep login``);
- ``pause`` and ``rejection`` patterns match by ``repository``: when a pattern's
  repository is, contains or sits inside a directory the plan's checks run in.

Independently of any pattern, a command check whose ``timeout_seconds`` is
below the longest run the same command needed before is reported as a
``timeout_risk``: that is a fact about the plan, not a judgement to accept or
dismiss.

Each match is tiered by the operator's decision: ``warning`` (accepted),
``candidate`` (undecided), and, only with ``include_all``, ``settled`` and
``dismissed``."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import plans_session_ids, plans_snapshot, retro_decisions, retro_models
from .contracts import CommandCheck, read_completion_contract
from .verification_models import verification_context_from_plan

TIER_WARNING = "warning"
TIER_CANDIDATE = "candidate"
TIER_SETTLED = "settled"
TIER_DISMISSED = "dismissed"

MATCH_EXACT = "exact"
MATCH_SIMILAR = "similar"
MATCH_REPOSITORY = "repository"

#: A ``similar`` match needs at least this many leading argv words in common,
#: so ``just`` alone never links ``just lint`` to ``just test``.
SIMILAR_MIN_SHARED_WORDS = 2

#: Sessions whose handoff status says they are done carry no future risk.
_DONE_STATUSES = frozenset({"complete"})


@dataclass(frozen=True)
class PlanCheck:
    """One command check of one pending session, resolved for matching."""

    session: str
    name: str
    cwd: str
    argv: tuple[str, ...]
    timeout_seconds: float

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-ready row."""
        return {
            "session": self.session,
            "name": self.name,
            "cwd": self.cwd,
            "command": retro_models.display_command(self.argv),
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass(frozen=True)
class PlanMatchReport:
    """What the corpus says about one plan's pending sessions."""

    plan_dir: str
    root: str
    sessions_considered: tuple[str, ...]
    command_checks: int
    matches: tuple[dict[str, Any], ...]
    timeout_risks: tuple[dict[str, Any], ...]
    hidden: dict[str, int]

    @property
    def warning_count(self) -> int:
        """Accepted patterns plus timeout risks: what must be addressed."""
        return len(self.timeout_risks) + sum(
            1 for match in self.matches if match["tier"] == TIER_WARNING
        )

    @property
    def candidate_count(self) -> int:
        """Undecided patterns: advice the plan should weigh."""
        return sum(1 for match in self.matches if match["tier"] == TIER_CANDIDATE)

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-ready report."""
        return {
            "plan_dir": self.plan_dir,
            "root": self.root,
            "sessions_considered": list(self.sessions_considered),
            "command_checks": self.command_checks,
            "warning_count": self.warning_count,
            "candidate_count": self.candidate_count,
            "matches": list(self.matches),
            "timeout_risks": list(self.timeout_risks),
            "hidden": dict(self.hidden),
        }


def plan_command_checks(
    plan_dir: str | Path, cwd: str | Path
) -> tuple[str, tuple[str, ...], list[PlanCheck]]:
    """Return the root, pending session ids and resolved command checks."""
    snapshot = plans_snapshot.inspect_plan(plan_dir)
    context = verification_context_from_plan(plan_dir, cwd)
    sessions: list[str] = []
    checks: list[PlanCheck] = []
    for status in snapshot.sessions:
        if str(status.status).lower() in _DONE_STATUSES:
            continue
        sessions.append(status.id)
        session_id = plans_session_ids.parse_session_id(status.id)
        contract = read_completion_contract(plan_dir, session_id)
        if contract is None:
            continue
        for check in contract.verify.checks:
            if not isinstance(check, CommandCheck):
                continue
            resolved = context.resolve_check(check)
            checks.append(
                PlanCheck(
                    session=status.id,
                    name=check.name,
                    cwd=str(resolved.cwd),
                    argv=tuple(check.argv),
                    timeout_seconds=check.timeout_seconds,
                )
            )
    return str(context.root), tuple(sessions), checks


def _shared_prefix(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    count = 0
    for a, b in zip(left, right, strict=False):
        if a != b:
            break
        count += 1
    return count


def _check_match(pattern_key: dict[str, Any], check: PlanCheck) -> str | None:
    if pattern_key.get("cwd") != check.cwd:
        return None
    argv = tuple(pattern_key.get("argv") or ())
    if argv == check.argv:
        return MATCH_EXACT
    shared = _shared_prefix(argv, check.argv)
    if shared >= SIMILAR_MIN_SHARED_WORDS and shared == min(len(argv), len(check.argv)):
        return MATCH_SIMILAR
    return None


def _related(path_a: str, path_b: str) -> bool:
    a = Path(path_a)
    b = Path(path_b)
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _tier(pattern: dict[str, Any], decision: retro_decisions.Decision | None) -> str:
    if decision is not None and decision.decision == retro_decisions.DECISION_DISMISSED:
        return TIER_DISMISSED
    if pattern["status"] == retro_models.STATUS_SETTLED:
        return TIER_SETTLED
    if decision is not None and decision.decision == retro_decisions.DECISION_ACCEPTED:
        return TIER_WARNING
    return TIER_CANDIDATE


def match_plan(
    plan_dir: str | Path,
    cwd: str | Path,
    report: retro_models.RetroReport,
    decisions: dict[str, retro_decisions.Decision],
    *,
    include_all: bool = False,
) -> PlanMatchReport:
    """Return every pattern and timeout risk that applies to the plan."""
    root, sessions, checks = plan_command_checks(plan_dir, cwd)
    plan_paths = {root, *(check.cwd for check in checks)}
    matches: list[dict[str, Any]] = []
    hidden = {TIER_SETTLED: 0, TIER_DISMISSED: 0}
    for pattern in report.patterns if sessions else ():
        matched_checks: list[dict[str, Any]] = []
        kind: str | None = None
        if pattern["family"] == retro_models.FAMILY_CHECK:
            for check in checks:
                found = _check_match(pattern["key"], check)
                if found is None:
                    continue
                matched_checks.append(check.to_dict() | {"match": found})
                if kind != MATCH_EXACT:
                    kind = found
        elif pattern.get("repo") and any(
            _related(pattern["repo"], path) for path in plan_paths
        ):
            kind = MATCH_REPOSITORY
        if kind is None:
            continue
        decision = decisions.get(pattern["id"])
        tier = _tier(pattern, decision)
        if tier in hidden and not include_all:
            hidden[tier] += 1
            continue
        matches.append(
            {
                "tier": tier,
                "match": kind,
                "pattern_id": pattern["id"],
                "family": pattern["family"],
                "title": pattern["title"],
                "signals": pattern["signals"],
                "status": pattern["status"],
                "advice": pattern["advice"],
                "evidence": pattern["evidence"],
                "decision_note": decision.note if decision is not None else None,
                "sessions": sorted(
                    {row["session"] for row in matched_checks},
                    key=_session_order,
                ),
                "checks": matched_checks,
            }
        )
    tier_rank = {TIER_WARNING: 0, TIER_CANDIDATE: 1, TIER_SETTLED: 2, TIER_DISMISSED: 3}
    matches.sort(key=lambda match: tier_rank[match["tier"]])

    timeout_risks: list[dict[str, Any]] = []
    for check in checks:
        history = report.check_durations.get((check.cwd, check.argv))
        if history is None:
            continue
        runs, p90, longest = history
        if check.timeout_seconds >= longest:
            continue
        timeout_risks.append(
            check.to_dict()
            | {
                "observed_runs": runs,
                "observed_p90_seconds": round(p90, 1),
                "observed_max_seconds": round(longest, 1),
                "advice": (
                    f"Raise `timeout_seconds` from {check.timeout_seconds:g} to at "
                    f"least {suggested_timeout(longest):g}: this command has "
                    f"needed up to {longest:.0f}s in {runs} past run(s)."
                ),
            }
        )
    return PlanMatchReport(
        plan_dir=str(plan_dir),
        root=root,
        sessions_considered=sessions,
        command_checks=len(checks),
        matches=tuple(matches),
        timeout_risks=tuple(timeout_risks),
        hidden=hidden,
    )


def suggested_timeout(longest_seconds: float) -> float:
    """Headroom over the longest observed run, rounded up to a whole minute."""
    padded = longest_seconds * 1.5
    minutes = -(-padded // 60)
    return float(min(max(minutes * 60, 60.0), 3600.0))


def _session_order(session_id: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in session_id.split("."))
    except ValueError:
        return (10**9,)
