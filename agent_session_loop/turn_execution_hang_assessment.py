"""The per-tick verdict published by the hang sentinel."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class HangAssessment:
    """One heartbeat-tick verdict from :class:`HangSentinel`.

    ``suspected`` is the current (possibly refreshed) suspicion block or
    ``None``; ``transition`` is ``"suspected"``/``"cleared"`` only on the tick
    the state actually flips; ``retracted`` carries the old block on
    ``"cleared"`` so the event and notification can name what was withdrawn.
    ``generation`` is the sentinel activity generation the verdict sampled;
    ``confirm_assessment`` rejects the verdict at fold time when output has
    resumed since, so a stale suspicion can never be persisted after a newer
    clear.

    ``cpu_progress`` is the tick's raw CPU sampling result, published whenever
    a process tree was sampled — including ticks that raise no suspicion at
    all. A supervisor deciding on idle time alone has no ``suspected`` block to
    read, and a silent turn whose tree is burning CPU is working, not hung. Its
    ``cpu_total_seconds`` is accumulated by process identity rather than summed
    over the live tree, so consecutive ticks prove the delta and its
    non-negativity. ``None`` means no fresh sample this tick and must never be
    read as "not progressing".
    """

    suspected: dict[str, Any] | None = None
    transition: str | None = None
    retracted: dict[str, Any] | None = None
    generation: int = 0
    cpu_progress: dict[str, Any] | None = None
    input_wait_active: bool = False
