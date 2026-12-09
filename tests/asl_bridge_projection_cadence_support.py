"""Shared helpers for the bridge projection cadence tests."""

from __future__ import annotations

from typing import Any

from agent_session_loop import bridge_session, bridge_workers


class ProjectionCadenceHelpers:
    """Builds sessions and workers on a fake clock."""

    def _session(
        self, cost: float
    ) -> tuple[bridge_session.BridgeSession, list[float], list[int]]:
        clock = [0.0]
        builds: list[int] = []

        def build() -> dict[str, Any]:
            builds.append(1)
            clock[0] += cost
            return {
                "digest": "d",
                "row_count": len(builds),
                "rows": [],
                "warnings": [],
                "truncated": False,
            }

        session = bridge_session.BridgeSession(
            snapshot_builder=build, clock=lambda: clock[0], poll_interval=1.0
        )
        return session, clock, builds

    def _worker(
        self, cost: float, interval: float = 1.0
    ) -> tuple[bridge_workers.ProjectionWorker, list[float], list[int]]:
        clock = [0.0]
        builds: list[int] = []

        def build() -> dict[str, Any]:
            builds.append(1)
            clock[0] += cost
            return {
                "digest": f"d{len(builds)}",
                "row_count": len(builds),
                "rows": [],
                "warnings": [],
                "truncated": False,
            }

        worker = bridge_workers.ProjectionWorker(
            build, interval=interval, clock=lambda: clock[0]
        )
        return worker, clock, builds
