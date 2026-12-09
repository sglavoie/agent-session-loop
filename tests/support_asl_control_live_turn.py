"""Shared monotonic clock for the live-turn scheduler and wakeup tests."""

from __future__ import annotations


class LiveTurnClock:
    """A deterministic clock whose ``wait`` advances time instead of sleeping."""

    def __init__(self) -> None:
        self.now = 0.0
        self.waits: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def wait(self, delay: float) -> bool:
        self.waits.append(delay)
        self.now += delay
        return False
