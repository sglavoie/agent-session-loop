"""Preview what a reconciliation pass would have to decide, writing nothing.

The preview is the read half of the two-step repair protocol described in
:mod:`agent_session_loop.assurance_reconcile`. It reads the inbox and reports
the bindings that are safe to add, the pairs the catalog thinks might be one
defect, and the digest of the identity state it read all that from.

Nothing here decides a merge. Every candidate reason the catalog offers is
semantic -- normalized summaries, invariant keys, file paths -- so a rule that
acted on one would let rewording a finding merge two unrelated defects. A
suggestion stays ``review`` until a person rules on it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import assurance_ledger as ledger
from .assurance_models_primitives import identity_key_for_issue, issue_id_number
from .assurance_models_reconcile import (
    BindDecision,
    ReconciliationManifest,
    ReviewDecision,
)
from .assurance_projection import (
    AssuranceProjection,
    IdentityCandidate,
    candidate_order,
    issue_pair_key,
)

#: The manifest binds a key that already names a different issue. Rebinding is
#: refused rather than performed: a key that can be repointed is not a name.
IDENTITY_KEY_CONFLICT = ledger.ERROR_IDENTITY_KEY_CONFLICT

#: Suggested pairs one preview reports. A reviewer handed more pairs than this
#: is being asked to redo the matching rather than to confirm it.
MAX_PREVIEW_PAIRS = 200


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class BlockedBinding:
    """One issue the preview cannot offer a safe binding for, and why."""

    issue_id: str
    identity_key: str
    reason: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "issue_id": self.issue_id,
            "identity_key": self.identity_key,
            "reason": self.reason,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ReconciliationPreview:
    """What one reconciliation pass would have to decide, with nothing decided.

    The preview carries a whole manifest rather than describing one, so the
    reviewer's job is to rewrite the ``review`` entries of a file that already
    validates rather than to author one against a schema.
    """

    catalog_digest: str
    generated_at: str
    issue_count: int = 0
    bound_count: int = 0
    bindings: tuple[BindDecision, ...] = ()
    blocked: tuple[BlockedBinding, ...] = ()
    unresolved: tuple[ReviewDecision, ...] = ()
    truncated_pairs: int = 0
    #: Pairs the catalog suggested that a standing ruling already answered.
    #: Reported rather than hidden, so a reviewer can see the difference between
    #: a quiet inbox and matching that stopped working.
    suppressed_pairs: int = 0

    @property
    def manifest(self) -> ReconciliationManifest:
        """The manifest a reviewer edits: every safe binding, every open pair."""
        return ReconciliationManifest(
            catalog_digest=self.catalog_digest,
            decisions=(*self.bindings, *self.unresolved),
            generated_at=self.generated_at,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "catalog_digest": self.catalog_digest,
            "generated_at": self.generated_at,
            "issue_count": self.issue_count,
            "bound_count": self.bound_count,
            "unbound_count": len(self.bindings) + len(self.blocked),
            "bindings": [item.to_dict() for item in self.bindings],
            "blocked": [item.to_dict() for item in self.blocked],
            "unresolved": [item.to_dict() for item in self.unresolved],
            "truncated_pairs": self.truncated_pairs,
            "suppressed_pairs": self.suppressed_pairs,
            "manifest": self.manifest.to_dict(),
        }


def _safe_bindings(
    inbox: AssuranceProjection,
) -> tuple[tuple[BindDecision, ...], tuple[BlockedBinding, ...]]:
    """Propose each canonical issue its own key, and report the ones already taken.

    Only an issue's minted ``issue.asi-N`` is ever proposed. Any other key would
    be a name chosen for the issue rather than derived from it, which is the one
    thing identity keys exist to rule out, and no automatic rule can say which of
    two issues should inherit a key that names a third.
    """
    bindings: list[BindDecision] = []
    blocked: list[BlockedBinding] = []
    for issue in inbox.issues:
        key = identity_key_for_issue(issue.issue_id)
        owner = inbox.identity_bindings.get(key)
        if owner is None:
            bindings.append(BindDecision(issue_id=issue.issue_id, identity_key=key))
        elif inbox.resolve(owner) != issue.issue_id:
            blocked.append(
                BlockedBinding(
                    issue_id=issue.issue_id,
                    identity_key=key,
                    reason=IDENTITY_KEY_CONFLICT,
                    detail=(
                        f"{key} already names {inbox.resolve(owner)}, so "
                        f"{issue.issue_id} has no key it can be given without "
                        "renaming another issue"
                    ),
                )
            )
    return tuple(bindings), tuple(blocked)


def _suggested_pairs(
    inbox: AssuranceProjection, *, limit: int = MAX_PREVIEW_PAIRS
) -> tuple[tuple[ReviewDecision, ...], int, int]:
    """Return the pairs the catalog thinks might be one defect, strongest first.

    Each pair is asked about once. The catalog is symmetric for most reasons --
    issue A lists B and B lists A -- and offering both would make a reviewer rule
    on one question twice, with the two orderings looking like two decisions.

    A pair a standing ruling already answers is counted and dropped. The catalog
    goes on matching it, because the reasons that matched it are still true; what
    changed is that someone read them and said no.
    """
    catalog = inbox.catalog
    strongest: dict[tuple[str, str], IdentityCandidate] = {}
    for issue in inbox.issues:
        for candidate in catalog.candidates(issue.finding):
            if candidate.issue_id == issue.issue_id:
                continue
            pair = issue_pair_key(issue.issue_id, candidate.issue_id)
            # Both directions are recorded under the higher-numbered ID so the
            # two sightings of one pair can be folded together at all.
            named = IdentityCandidate(
                issue_id=pair[1],
                reasons=candidate.reasons,
                similarity=candidate.similarity,
            )
            previous = strongest.get(pair)
            strongest[pair] = named if previous is None else previous.merged(named)
    settled = {pair for pair in strongest if inbox.is_kept_distinct(*pair)}
    ordered = sorted(
        (
            (pair, candidate)
            for pair, candidate in strongest.items()
            if pair not in settled
        ),
        key=lambda item: (candidate_order(item[1]), issue_id_number(item[0][0])),
    )
    return (
        tuple(
            ReviewDecision(
                issue_ids=pair,
                reasons=candidate.reasons,
                similarity=candidate.similarity,
            )
            for pair, candidate in ordered[:limit]
        ),
        max(len(ordered) - limit, 0),
        len(settled),
    )


def build_preview(
    inbox: AssuranceProjection,
    *,
    generated_at: str | None = None,
    limit: int = MAX_PREVIEW_PAIRS,
) -> ReconciliationPreview:
    """Describe what reconciling ``inbox`` would have to decide, writing nothing."""
    bindings, blocked = _safe_bindings(inbox)
    unresolved, truncated, suppressed = _suggested_pairs(inbox, limit=limit)
    return ReconciliationPreview(
        catalog_digest=inbox.catalog.digest,
        generated_at=generated_at or _utc_now(),
        issue_count=len(inbox.issues),
        bound_count=sum(1 for issue in inbox.issues if issue.identity_keys),
        bindings=bindings,
        blocked=blocked,
        unresolved=unresolved,
        truncated_pairs=truncated,
        suppressed_pairs=suppressed,
    )
