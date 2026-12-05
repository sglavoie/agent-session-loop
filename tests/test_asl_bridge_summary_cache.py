"""Bridge walks reuse settled plan summaries until their files move."""

from __future__ import annotations

import os
import socket
import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import (
    bridge_projection,
    bridge_summary_cache,
    plan_summary,
    plan_summary_model,
    plans_files,
    state,
)

from .support import (
    _discovered,
    _make_summary_plan,
    _write_lock_file,
    _write_state_payload,
    write_plan,
)

FINISHED_OK = {
    "ok": True,
    "paused": False,
    "run_id": "20260619T110000Z-1",
    "harness": "claude",
    "run_started_at": "2026-06-19T11:00:00+00:00",
    "run_finished_at": "2026-06-19T11:30:00+00:00",
}


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class SummaryCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.plans_root = root / "plans"
        self.plans_root.mkdir()
        self.state_root = root / "state"
        self.clock = _Clock()
        self.cache = bridge_summary_cache.SummaryCache(clock=self.clock)

    # ----------------------------------------------------------------
    # Helpers

    def write_state(self, plan_dir: Path, payload: dict[str, Any]) -> None:
        _write_state_payload(
            plan_dir, self.state_root, {"plan_dir": str(plan_dir), **payload}
        )

    def recent_plan(self, name: str = "plan-recent") -> Path:
        plan_dir = _make_summary_plan(self.plans_root, name)
        self.write_state(plan_dir, FINISHED_OK)
        return plan_dir

    def complete_plan(self, name: str = "plan-complete") -> Path:
        plan_dir = self.plans_root / name
        write_plan(plan_dir, ("complete", "complete"))
        canonical = plans_files.canonicalize_path(plan_dir)
        self.write_state(canonical, FINISHED_OK)
        return canonical

    def snapshot(self, *, cached: bool = True) -> dict[str, Any]:
        return bridge_projection.build_runs_snapshot(
            state_dir=self.state_root,
            plan_roots=(self.plans_root,),
            include_default_dirs=False,
            summary_cache=self.cache if cached else None,
        )

    def summarize(self, plan_dir: Path) -> tuple[plan_summary_model.PlanSummary, int]:
        """One cached summary, and how many real builds it took (0 or 1)."""
        builds: list[int] = []
        discovered = _discovered(plan_dir)

        def build() -> plan_summary_model.PlanSummary:
            builds.append(1)
            return plan_summary.build_plan_summary(
                discovered, state_dir=self.state_root, reclaim=False
            )

        summary = self.cache.summary(discovered, state_dir=self.state_root, build=build)
        return summary, len(builds)

    # ----------------------------------------------------------------
    # What a walk serves

    def test_a_cached_walk_serves_the_same_snapshot_as_a_fresh_one(self) -> None:
        self.recent_plan()
        self.complete_plan()
        _make_summary_plan(self.plans_root, "plan-ready")
        failed = _make_summary_plan(self.plans_root, "plan-failed")
        self.write_state(failed, {**FINISHED_OK, "ok": False})

        fresh = self.snapshot(cached=False)
        first = self.snapshot()
        second = self.snapshot()

        self.assertEqual(fresh["digest"], first["digest"])
        self.assertEqual(fresh["digest"], second["digest"])
        self.assertEqual(1, second["row_count"])
        # Three settled plans served from the cache; the failed one rebuilt.
        self.assertEqual(3, self.cache.hits)
        self.assertEqual(3, len(self.cache))

    def test_a_settled_plan_is_summarized_once_while_its_files_stand_still(
        self,
    ) -> None:
        plan_dir = self.recent_plan()

        first, first_builds = self.summarize(plan_dir)
        again, again_builds = self.summarize(plan_dir)

        self.assertEqual("recent", first.primary_state)
        self.assertEqual((1, 0), (first_builds, again_builds))
        self.assertIs(first, again)

    # ----------------------------------------------------------------
    # What invalidates a kept summary

    def test_a_state_file_rewrite_is_seen_on_the_next_walk(self) -> None:
        plan_dir = self.recent_plan()
        self.assertEqual(0, self.snapshot()["row_count"])

        self.write_state(plan_dir, {**FINISHED_OK, "ok": False})

        rows = self.snapshot()["rows"]
        self.assertEqual(["failed"], [row["primary_state"] for row in rows])

    def test_a_session_file_edit_is_seen_on_the_next_walk(self) -> None:
        plan_dir = self.recent_plan()
        self.assertEqual("recent", self.summarize(plan_dir)[0].primary_state)

        write_plan(plan_dir, ("complete", "complete"))

        summary, builds = self.summarize(plan_dir)
        self.assertEqual(1, builds)
        self.assertEqual("complete", summary.primary_state)

    def test_an_append_to_the_events_log_invalidates_the_summary(self) -> None:
        plan_dir = self.recent_plan()
        events_path = state.plan_state_dir(plan_dir, self.state_root) / "events.jsonl"
        events_path.write_text("", encoding="utf-8")
        self.summarize(plan_dir)

        with events_path.open("a", encoding="utf-8") as handle:
            handle.write('{"event": "noted"}\n')

        self.assertEqual(1, self.summarize(plan_dir)[1])

    def test_a_lock_appearing_moves_a_settled_plan_into_the_queue(self) -> None:
        plan_dir = self.recent_plan()
        self.assertEqual(0, self.snapshot()["row_count"])

        _write_lock_file(
            plan_dir, self.state_root, pid=os.getpid(), hostname=socket.gethostname()
        )
        self.write_state(
            plan_dir,
            {
                **FINISHED_OK,
                "run_finished_at": None,
                "active_turn": {"session_id": "1", "turn_index": 1},
            },
        )

        rows = self.snapshot()["rows"]
        self.assertEqual(["running"], [row["primary_state"] for row in rows])

    def test_a_kept_summary_expires_after_its_maximum_age(self) -> None:
        plan_dir = self.recent_plan()
        self.summarize(plan_dir)

        self.clock.now += bridge_summary_cache.SUMMARY_CACHE_MAX_AGE_SECONDS - 0.1
        self.assertEqual(0, self.summarize(plan_dir)[1])
        self.clock.now += 0.2
        self.assertEqual(1, self.summarize(plan_dir)[1])

    def test_a_change_to_the_discovered_plan_invalidates_the_summary(self) -> None:
        plan_dir = self.recent_plan()
        discovered = _discovered(plan_dir)
        self.cache.summary(
            discovered,
            state_dir=self.state_root,
            build=lambda: plan_summary.build_plan_summary(
                discovered, state_dir=self.state_root, reclaim=False
            ),
        )
        relabelled = _discovered(plan_dir, label="renamed")
        builds: list[int] = []

        def build() -> plan_summary_model.PlanSummary:
            builds.append(1)
            return plan_summary.build_plan_summary(
                relabelled, state_dir=self.state_root, reclaim=False
            )

        summary = self.cache.summary(relabelled, state_dir=self.state_root, build=build)

        self.assertEqual([1], builds)
        self.assertEqual("renamed", summary.label)

    # ----------------------------------------------------------------
    # What is never kept

    def test_a_plan_in_the_intervention_queue_is_rebuilt_every_walk(self) -> None:
        plan_dir = _make_summary_plan(self.plans_root, "plan-failed")
        self.write_state(plan_dir, {**FINISHED_OK, "ok": False})

        builds = [self.summarize(plan_dir)[1] for _ in range(3)]

        self.assertEqual([1, 1, 1], builds)
        self.assertEqual(0, len(self.cache))

    def test_a_summary_whose_files_moved_mid_build_is_not_kept(self) -> None:
        plan_dir = self.recent_plan()
        discovered = _discovered(plan_dir)

        def build_then_write() -> plan_summary_model.PlanSummary:
            summary = plan_summary.build_plan_summary(
                discovered, state_dir=self.state_root, reclaim=False
            )
            (plan_dir / "notes.md").write_text("late\n", encoding="utf-8")
            return summary

        self.cache.summary(
            discovered, state_dir=self.state_root, build=build_then_write
        )

        self.assertEqual(0, len(self.cache))

    def test_a_vanished_plan_is_forgotten(self) -> None:
        kept = self.recent_plan("plan-kept")
        gone = self.recent_plan("plan-gone")
        self.summarize(kept)
        self.summarize(gone)

        self.cache.retain([_discovered(kept)])

        self.assertEqual(1, len(self.cache))
        self.assertEqual(0, self.summarize(kept)[1])

    def test_an_unreadable_plan_directory_fingerprints_as_absent(self) -> None:
        missing = self.plans_root / "never-written"

        fingerprint = bridge_summary_cache.plan_fingerprint(
            _discovered(missing), state_dir=self.state_root
        )

        self.assertEqual((("plan", None), ("state", None)), fingerprint)


if __name__ == "__main__":
    unittest.main()
