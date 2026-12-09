"""Review-cycle vocabulary: the cycle machine, its transition, and the finding delta.

The data shapes :mod:`agent_session_loop.review_transitions` classifies a review
cycle with. Nothing here imports that module or the runner.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from . import review_continuation
from .review_continuation import (
    REVIEW_CYCLE_DISPOSITION_ALL_CLEAR,
    REVIEW_CYCLE_DISPOSITION_CAP_EXHAUSTED,
    REVIEW_CYCLE_DISPOSITION_CYCLES_DISABLED,
    REVIEW_CYCLE_DISPOSITION_GROUP_EXHAUSTED,
    REVIEW_CYCLE_DISPOSITION_REPEATED,
    REVIEW_CYCLE_DISPOSITION_UNSTRUCTURED,
)
from .transitions import StateMachine

ReviewCycleState = Literal[
    "reviewed", "materializing", "settled", "reopened", "refused"
]
ReviewCycleEvent = Literal["settle", "materialize", "reopen", "refuse"]

#: One review cycle's lifecycle. ``settled`` is reachable from
#: ``materializing`` as well as from ``reviewed``: an artifact re-read that
#: reports no findings leaves nothing to repair, which is an all-clear rather
#: than a refusal.
REVIEW_CYCLE_MACHINE = StateMachine(
    name="review-cycle",
    initial="reviewed",
    table={
        "reviewed": {"settle": "settled", "materialize": "materializing"},
        "materializing": {
            "settle": "settled",
            "reopen": "reopened",
            "refuse": "refused",
        },
        "settled": {},
        "reopened": {},
        "refused": {},
    },
)

ReviewCycleAction = Literal["complete", "materialize", "continue", "paused"]

#: Dispositions a cycle can settle on without ever authoring repair children.
SETTLING_DISPOSITIONS: tuple[str, ...] = (
    REVIEW_CYCLE_DISPOSITION_ALL_CLEAR,
    REVIEW_CYCLE_DISPOSITION_UNSTRUCTURED,
    REVIEW_CYCLE_DISPOSITION_REPEATED,
    REVIEW_CYCLE_DISPOSITION_CYCLES_DISABLED,
    REVIEW_CYCLE_DISPOSITION_CAP_EXHAUSTED,
    REVIEW_CYCLE_DISPOSITION_GROUP_EXHAUSTED,
)


@dataclass(frozen=True)
class ReviewCycleTransition:
    """What one review cycle resolved to, and how the run continues."""

    event: ReviewCycleEvent | None
    state: ReviewCycleState
    action: ReviewCycleAction
    disposition: str | None = None
    pause_reason: str | None = None

    @property
    def settles(self) -> bool:
        return self.state == "settled"


@dataclass(frozen=True)
class FindingDelta:
    """How this cycle's findings compare with the previous cycle's.

    Index-aligned throughout: ``current`` and ``current_keys`` describe the same
    findings in the same order, which is what lets a repeat be attributed to the
    finding that caused it.
    """

    current: tuple[str, ...]
    current_keys: tuple[str, ...]
    previous: tuple[str, ...]
    previous_keys: tuple[str, ...]
    repeated_positions: tuple[int, ...]

    @property
    def repeated(self) -> tuple[str, ...]:
        return tuple(self.current[position] for position in self.repeated_positions)

    @property
    def repeated_keys(self) -> tuple[str, ...]:
        return tuple(
            self.current_keys[position]
            for position in self.repeated_positions
            if position < len(self.current_keys)
        )

    @property
    def introduced(self) -> tuple[str, ...]:
        repeated = set(self.repeated_positions)
        return tuple(
            fingerprint
            for position, fingerprint in enumerate(self.current)
            if position not in repeated
        )

    @property
    def closed(self) -> tuple[str, ...]:
        """Previous findings this cycle no longer raises, by either lane.

        A finding whose *repeat key* survives is not closed even when its exact
        fingerprint moved: the same defect re-reported against a relocated
        evidence path is still open.
        """

        current_keys = set(self.current_keys)
        return tuple(
            fingerprint
            for position, fingerprint in enumerate(self.previous)
            if fingerprint not in self.current
            and not (
                position < len(self.previous_keys)
                and self.previous_keys[position] in current_keys
            )
        )


def diff_review_findings(
    *,
    fingerprints: Sequence[str] | None,
    repeat_keys: Sequence[str] | None,
    previous_fingerprints: Sequence[str],
    previous_repeat_keys: Sequence[str],
) -> FindingDelta:
    """Compare this cycle's findings with the previous cycle's.

    A ``None`` fingerprint list is a legacy Markdown-only verdict, which carries
    no structured findings at all; it compares as empty here and is classified
    separately by :func:`agent_session_loop.review_transitions.classify_review_cycle`.
    """

    current = tuple(fingerprints or ())
    current_keys = tuple(repeat_keys or ())
    return FindingDelta(
        current=current,
        current_keys=current_keys,
        previous=tuple(previous_fingerprints),
        previous_keys=tuple(previous_repeat_keys),
        repeated_positions=review_continuation.repeated_finding_positions(
            fingerprints=current,
            repeat_keys=current_keys,
            previous_fingerprints=previous_fingerprints,
            previous_repeat_keys=previous_repeat_keys,
        ),
    )
