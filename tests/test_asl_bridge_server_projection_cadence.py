"""Bridge projection cadence behavior.

Split from tests/test_asl_bridge_server.py."""

from __future__ import annotations

import unittest
from typing import Any

from agent_session_loop import (
    bridge_protocol,
    bridge_workers,
)

from .asl_bridge_projection_cadence_support import ProjectionCadenceHelpers

ASL_TEST_LANE = "integration"


class BridgeProjectionCadenceTests(ProjectionCadenceHelpers, unittest.TestCase):
    """A projection that costs more than the poll interval must not run back to back.

    Found against the installed bridge on a 444-plan corpus, where one
    projection took ten seconds: polling it every second left the server
    permanently mid-build, so it never returned to the select loop and no
    client ever received a snapshot within its read timeout.

    The cached-projection half below is what the protocol loop still does with
    whatever it is handed. The worker half is what it is handed: the walk runs
    on its own thread, so a request is answered from the last projection while
    the next one runs, and the next one is owed one interval after the last one
    started rather than one interval after it finished.
    """

    def test_interval_grows_to_the_cost_of_the_last_projection(self) -> None:
        session, _, _ = self._session(cost=10.0)

        self.assertEqual(1.0, session.projection_interval())
        session.poll()
        self.assertEqual(10.0, session.projection_interval())

    def test_request_inside_the_interval_reuses_the_polled_projection(self) -> None:
        session, clock, builds = self._session(cost=10.0)
        session.poll()

        clock[0] += 5.0
        session.runs_snapshot()
        self.assertEqual(1, len(builds))

        clock[0] += 6.0
        session.runs_snapshot()
        self.assertEqual(2, len(builds))

    def test_a_request_defers_the_next_poll_by_a_whole_interval(self) -> None:
        session, clock, builds = self._session(cost=10.0)

        session.runs_snapshot()

        self.assertEqual(clock[0] + 10.0, session.next_projection_at())
        self.assertEqual(1, len(builds))

    def test_a_cheap_corpus_still_reprojects_every_poll_interval(self) -> None:
        session, clock, builds = self._session(cost=0.0)
        session.poll()

        clock[0] += 1.5
        session.runs_snapshot()

        self.assertEqual(2, len(builds))

    # ----------------------------------------------------------------
    # The background worker: cadence, freshness, and what never waits.

    def test_an_overrunning_walk_owes_a_rest_in_proportion_to_its_cost(self) -> None:
        """The regression: walks that overran ran back to back and pinned a core."""
        worker, clock, _ = self._worker(cost=10.0)
        fraction = bridge_protocol.PROJECTION_MAX_BUSY_FRACTION
        rest = 10.0 * (1.0 / fraction - 1.0)

        owed = worker.cycle()

        self.assertGreater(owed, 0.0)
        self.assertAlmostEqual(rest, owed)
        self.assertAlmostEqual(fraction, 10.0 / (10.0 + owed))
        clock[0] += owed
        worker.cycle()
        self.assertAlmostEqual(
            10.0 + rest, worker.cadence()["observed_interval_seconds"]
        )

    def test_the_worker_never_walks_more_than_its_busy_fraction(self) -> None:
        for cost in (0.5, 1.0, 1.4, 3.0, 60.0):
            with self.subTest(cost=cost):
                worker, clock, builds = self._worker(cost=cost)
                for _ in range(10):
                    owed = worker.cycle()
                    clock[0] += owed
                busy = cost * len(builds) / clock[0]
                self.assertLessEqual(
                    busy, bridge_protocol.PROJECTION_MAX_BUSY_FRACTION + 1e-9
                )

    def test_a_walk_well_inside_the_interval_still_waits_out_the_interval(
        self,
    ) -> None:
        worker, clock, _ = self._worker(cost=0.01)

        self.assertAlmostEqual(0.99, worker.cycle())

    def test_the_busy_fraction_must_leave_the_worker_some_rest(self) -> None:
        for fraction in (0.0, -0.5, 1.5):
            with self.subTest(fraction=fraction), self.assertRaises(ValueError):
                bridge_workers.ProjectionWorker(
                    dict, interval=1.0, busy_fraction=fraction
                )

    def test_a_walk_inside_the_interval_waits_out_the_declared_cadence(self) -> None:
        worker, clock, _ = self._worker(cost=0.1)

        owed = worker.cycle()

        self.assertAlmostEqual(0.9, owed)
        clock[0] += owed
        worker.cycle()
        self.assertEqual(1.0, worker.cadence()["observed_interval_seconds"])

    def test_the_cadence_reports_the_measured_bound_not_the_declared_floor(
        self,
    ) -> None:
        worker, clock, _ = self._worker(cost=10.0)
        worker.cycle()
        worker.cycle()

        clock[0] += 2.0
        cadence = worker.cadence()

        rest = 10.0 * (1.0 / bridge_protocol.PROJECTION_MAX_BUSY_FRACTION - 1.0)
        self.assertEqual(1.0, cadence["interval_seconds"])
        self.assertEqual(10.0, cadence["build_seconds"])
        self.assertEqual(2.0, cadence["age_seconds"])
        self.assertEqual(10.0 + rest, cadence["observed_interval_seconds"])
        # Read at the start of a ten-second walk, ten seconds old when it
        # landed, two seconds old since, and not replaced until the rest that
        # walk owes and the next walk have both run.
        self.assertEqual(22.0 + rest, cadence["staleness_bound_seconds"])
        self.assertEqual(0, cadence["failed_projections"])

    def test_a_failed_walk_is_counted_and_does_not_replace_the_last_projection(
        self,
    ) -> None:
        clock = [0.0]
        outcomes: list[str] = ["ok", "boom"]

        def build() -> dict[str, Any]:
            clock[0] += 1.0
            if outcomes.pop(0) == "boom":
                raise OSError("the corpus went away")
            return {
                "digest": "d1",
                "row_count": 0,
                "rows": [],
                "warnings": [],
                "truncated": False,
            }

        worker = bridge_workers.ProjectionWorker(
            build, interval=1.0, clock=lambda: clock[0]
        )
        worker.cycle()
        worker.cycle()

        self.assertEqual("d1", worker.latest()["digest"])
        self.assertEqual(1, worker.cadence()["failed_projections"])

    def test_a_failed_walk_does_not_retime_the_snapshot_that_stays_published(
        self,
    ) -> None:
        """The regression: a cheap failure made an expensive walk look cheap."""
        clock = [0.0]
        costs: list[float] = [10.0, 0.1]

        def build() -> dict[str, Any]:
            cost = costs.pop(0)
            clock[0] += cost
            if cost == 0.1:
                raise OSError("the corpus went away")
            return {
                "digest": "d1",
                "row_count": 0,
                "rows": [],
                "warnings": [],
                "truncated": False,
            }

        worker = bridge_workers.ProjectionWorker(
            build, interval=1.0, clock=lambda: clock[0]
        )
        worker.cycle()
        after_success = worker.cadence()
        worker.cycle()
        cadence = worker.cadence()

        self.assertEqual("d1", worker.latest()["digest"])
        # The published walk cost ten seconds and is now 0.1 seconds old; the
        # failure that aged it must not claim to have built it in 0.1.
        self.assertEqual(10.0, cadence["build_seconds"])
        self.assertEqual(0.1, cadence["age_seconds"])
        rest = 10.0 * (1.0 / bridge_protocol.PROJECTION_MAX_BUSY_FRACTION - 1.0)
        self.assertAlmostEqual(20.1 + rest, cadence["staleness_bound_seconds"])
        self.assertEqual(
            after_success["observed_interval_seconds"],
            cadence["observed_interval_seconds"],
        )
        self.assertEqual(1, cadence["failed_projections"])


if __name__ == "__main__":
    unittest.main()
