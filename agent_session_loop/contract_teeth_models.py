"""Verdicts, errors and result records shared by ``asl contract-teeth``."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import plans_errors
from .verification_models import (
    VerificationResult,
)

Verdict = Literal["bites", "toothless", "inconclusive"]
Side = Literal["after", "before"]
RangeSource = Literal["recorded", "explicit", "unchanged"]

VERDICT_BITES: Verdict = "bites"
VERDICT_TOOTHLESS: Verdict = "toothless"
VERDICT_INCONCLUSIVE: Verdict = "inconclusive"

#: Per-gate outcomes across the two sides. ``bites``: passes after, fails
#: before. ``blunt``: passes on both sides (normal for lint-style gates, which
#: is why only the recipe as a whole is judged). ``unproven``: fails after, so
#: its before result says nothing.
GateTeeth = Literal["bites", "blunt", "unproven"]


class TeethError(plans_errors.PlanError):
    """A teeth check that could not be set up; ``reason`` is the JSON reason."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class RepositoryRange:
    """The before and after revisions of one repository for one session.

    ``alias`` is ``None`` for a legacy single-repository plan. ``source_root``
    is the Git top-level the worktrees are created from, and ``relative`` is
    where that checkout sits inside a side's scratch root: the registry path
    for a registered plan, ``"."`` for a legacy one.
    """

    alias: str | None
    source_root: Path
    relative: str
    before: str
    after: str
    before_source: RangeSource
    after_source: RangeSource
    run_id: str | None = None

    @property
    def changed(self) -> bool:
        return self.before != self.after

    def payload(self) -> dict[str, Any]:
        return {
            "repo": self.alias,
            "source_root": str(self.source_root),
            "before": self.before,
            "after": self.after,
            "before_source": self.before_source,
            "after_source": self.after_source,
            "run_id": self.run_id,
            "changed": self.changed,
        }


@dataclass(frozen=True)
class GateComparison:
    name: str
    kind: str
    repo: str | None
    after: str
    before: str | None
    teeth: GateTeeth
    before_failure_reason: str | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.kind,
            "repo": self.repo,
            "after": self.after,
            "before": self.before,
            "teeth": self.teeth,
            "before_failure_reason": self.before_failure_reason,
        }


@dataclass(frozen=True)
class TeethResult:
    session_id: str
    verdict: Verdict
    ranges: tuple[RepositoryRange, ...]
    after: VerificationResult
    before: VerificationResult | None
    gates: tuple[GateComparison, ...]
    scratch_dir: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def biting_gates(self) -> tuple[str, ...]:
        return tuple(gate.name for gate in self.gates if gate.teeth == "bites")

    def payload(self) -> dict[str, Any]:
        return {
            "session": self.session_id,
            "verdict": self.verdict,
            "ranges": [entry.payload() for entry in self.ranges],
            "after_passed": self.after.passed,
            "before_passed": None if self.before is None else self.before.passed,
            "gates": [gate.payload() for gate in self.gates],
            "biting_gates": list(self.biting_gates),
            "scratch_dir": self.scratch_dir,
            "notes": list(self.notes),
        }
