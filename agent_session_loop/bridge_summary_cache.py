"""Reuse settled plan summaries across bridge walks while their files stand still.

A projection walk summarizes every discovered plan, but most of a corpus is
settled: ``ready``, ``recent`` and ``complete`` plans produce no row and change
only when a file under them changes. Summarizing each of them from scratch every
second read thousands of files per walk to learn nothing. This cache keeps the
summary of a settled plan and serves it again for as long as a cheap stat-only
fingerprint of the plan's inputs is unchanged.

Only settled summaries are kept. Every state in the intervention queue can move
without a file changing: a lock's holder dies, a reply wait expires. Those
plans are summarized afresh on every walk, as before. A summary is also never
served past ``max_age_seconds``, which bounds how long an input the fingerprint
does not see can go unnoticed.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from . import state
from .plan_pins_models import DiscoveredPlan
from .plan_summary_model import PlanSummary, PrimaryState

# States whose summary is a function of files alone. A plan in any other state
# is rebuilt on every walk, because its state can change with no file changing.
CACHEABLE_PRIMARY_STATES: frozenset[PrimaryState] = frozenset(
    {"ready", "recent", "complete"}
)

# The longest a cached summary is served without being rebuilt, whatever its
# fingerprint says. Long enough that a settled corpus costs one full summary per
# plan per interval; short enough that an input the fingerprint misses is
# corrected within it.
SUMMARY_CACHE_MAX_AGE_SECONDS = 60.0

# One stat entry: name, kind, inode, size, modification time.
_Entry = tuple[str, int, int, int, int]
Fingerprint = tuple[tuple[str, tuple[_Entry, ...] | None], ...]


def _directory_entries(root: Path) -> tuple[_Entry, ...] | None:
    """Stat a directory and its immediate children, or ``None`` if unreadable.

    The directory's own entry catches children appearing, vanishing, or being
    replaced by rename, since all three rewrite the directory. The children's
    entries catch writes in place, such as an append to ``events.jsonl``. A
    summary reads only top-level files of the plan and its state directory;
    deeper reads (a live turn's artifacts) belong to states never cached.
    """
    try:
        own = root.stat()
        entries = [("", own.st_mode, own.st_ino, own.st_size, own.st_mtime_ns)]
        with os.scandir(root) as children:
            for child in children:
                try:
                    info = child.stat(follow_symlinks=True)
                except OSError:
                    entries.append((child.name, -1, 0, 0, 0))
                    continue
                entries.append(
                    (
                        child.name,
                        info.st_mode,
                        info.st_ino,
                        info.st_size,
                        info.st_mtime_ns,
                    )
                )
    except OSError:
        return None
    entries.sort()
    return tuple(entries)


def plan_fingerprint(
    plan: DiscoveredPlan, *, state_dir: str | Path | None
) -> Fingerprint:
    """Stat-only identity of everything a settled plan's summary reads."""
    plan_dir = Path(plan.plan_dir)
    plan_state = state.plan_state_dir(plan_dir, state_dir)
    return (
        ("plan", _directory_entries(plan_dir)),
        ("state", _directory_entries(plan_state)),
    )


@dataclass(frozen=True)
class _Cached:
    plan: DiscoveredPlan
    fingerprint: Fingerprint
    summary: PlanSummary
    built_at: float


class SummaryCache:
    """Settled plan summaries keyed by plan directory, owned by one walker.

    Not thread-safe: the bridge's projection worker is its only caller.
    """

    def __init__(
        self,
        *,
        max_age_seconds: float = SUMMARY_CACHE_MAX_AGE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_age = max_age_seconds
        self._clock = clock
        self._entries: dict[str, _Cached] = {}
        self.hits = 0
        self.misses = 0

    def summary(
        self,
        plan: DiscoveredPlan,
        *,
        state_dir: str | Path | None,
        build: Callable[[], PlanSummary],
    ) -> PlanSummary:
        """Return the plan's summary, rebuilding it unless a fresh one is kept."""
        key = str(plan.plan_dir)
        fingerprint = plan_fingerprint(plan, state_dir=state_dir)
        now = self._clock()
        cached = self._entries.get(key)
        if (
            cached is not None
            and cached.plan == plan
            and cached.fingerprint == fingerprint
            and now - cached.built_at < self._max_age
        ):
            self.hits += 1
            return cached.summary
        self.misses += 1
        self._entries.pop(key, None)
        summary = build()
        # Kept only if nothing moved while it was built: a write that landed
        # mid-build may be half reflected, and the next walk must see it.
        if (
            summary.primary_state in CACHEABLE_PRIMARY_STATES
            and plan_fingerprint(plan, state_dir=state_dir) == fingerprint
        ):
            self._entries[key] = _Cached(plan, fingerprint, summary, now)
        return summary

    def retain(self, plans: Iterable[DiscoveredPlan]) -> None:
        """Forget every plan the latest discovery no longer reports."""
        keep = {str(plan.plan_dir) for plan in plans}
        for key in list(self._entries):
            if key not in keep:
                del self._entries[key]

    def __len__(self) -> int:
        return len(self._entries)
