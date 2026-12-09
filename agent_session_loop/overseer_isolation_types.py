"""Value types of the overseer isolation boundary."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from . import plans_files, run_contention

#: The access category a lock recovery is asked under. It is the same word
#: ``amx overseer policy`` accepts, so a grant obtained for one is the grant
#: presented to the other; a decision recorded against a different category is
#: an answer to a different question and is refused here.
ACCESS_MUTATION = "mutation"

Unresolved = Literal[
    "lock_unreadable",
    "ownership_unresolved",
    "claim_undeclared",
]

#: Every way a claim in the state root can fail to resolve. Treat these as a
#: consumer contract: an operator surface reads them, so a spelling change is a
#: contract change.
#:
#: * ``lock_unreadable`` -- the lock file could not be read or parsed at all.
#: * ``ownership_unresolved`` -- the lock parsed, but nothing observable here
#:   identifies its owner: no pid, no host naming a process table this host can
#:   consult, or an identity filed under the wrong plan hash.
#: * ``claim_undeclared`` -- the owner is resolved and the claim is not. A
#:   version 1 lock predates the repository declaration, so "declares nothing"
#:   never reads as "claims nothing".
UNRESOLVED_REASONS: tuple[Unresolved, ...] = (
    "lock_unreadable",
    "ownership_unresolved",
    "claim_undeclared",
)

Refusal = Literal[
    "unauthorized",
    "plan_unresolved",
    "no_lock",
    "owner_alive",
    "ownership_unresolved",
    "recovery_contended",
]

#: Every reason a targeted recovery did not happen. ``recovery_contended`` is
#: the only one that is not a judgement about the lock: it means another
#: process was mutating this plan's lock, or the payload changed, between the
#: proof and the removal -- so the removal was abandoned rather than forced.
RECOVERY_REFUSALS: tuple[Refusal, ...] = (
    "unauthorized",
    "plan_unresolved",
    "no_lock",
    "owner_alive",
    "ownership_unresolved",
    "recovery_contended",
)


@dataclass(frozen=True)
class Authorization:
    """One authorization answer, for one plan, under one access category.

    Caller-supplied rather than fetched here: AgentMux owns the decision, ASL
    owns the enforcement, and a boundary that could obtain its own permission
    would be a boundary that could grant it. ``request_digest`` is the identity
    of the question that was asked -- it proves which decision this is, not that
    the decision is genuine -- so it is required non-empty and never parsed.
    """

    plan_dir: str
    access: str
    allowed: bool
    request_digest: str

    def permits(self, canonical_plan_dir: Path) -> bool:
        """Whether this grant answers *this* plan's mutation question.

        Every clause fails closed. A grant that is not explicitly allowed, that
        answers another access category, that carries no request identity, or
        whose plan does not canonicalize onto the one in hand permits nothing.
        """
        if not self.allowed or self.access != ACCESS_MUTATION:
            return False
        if not self.request_digest:
            return False
        try:
            return plans_files.canonicalize_path(self.plan_dir) == canonical_plan_dir
        except OSError, ValueError:
            return False


@dataclass(frozen=True)
class UnresolvedClaim:
    """A claim in the state root this host could not resolve.

    Never a conflict and never a clearance. It is the evidence gap itself, kept
    as a first-class result so a caller cannot mistake "nothing overlapped" for
    "nothing could overlap".
    """

    lock_path: Path
    plan_dir: str
    pid: int | None
    hostname: str | None
    foreign_host: bool
    reason: Unresolved


@dataclass(frozen=True)
class Observation:
    """What the state root says about one plan's claim, having changed nothing.

    ``conflicts`` is the same tuple :func:`run_contention.detect_conflicts`
    would return over the same corpus; ``unresolved`` is everything that
    refusal is deliberately permissive about and an overseer must not be.
    """

    plan_dir: Path
    claimed: tuple[str, ...]
    conflicts: tuple[run_contention.RepositoryConflict, ...]
    unresolved: tuple[UnresolvedClaim, ...]

    @property
    def contended(self) -> bool:
        """Whether another owner demonstrably claims a repository of ours."""
        return bool(self.conflicts)

    @property
    def may_proceed(self) -> bool:
        """Whether the corpus positively supports acting on this plan.

        Requires both halves: no conflict, and no claim whose ownership went
        unresolved. Unresolved ownership is missing evidence, and missing
        evidence is never read as permission.
        """
        return not self.conflicts and not self.unresolved


@dataclass(frozen=True)
class Recovery:
    """The outcome of one targeted lock recovery."""

    plan_dir: Path
    lock_path: Path
    performed: bool
    refusal: Refusal | None
    message: str
