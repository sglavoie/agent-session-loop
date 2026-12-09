"""Stand-ins for the run context the completion boundary is driven through."""

from __future__ import annotations

import argparse
import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import (
    events,
    plans_models,
    plans_snapshot,
    run_completion,
    run_completion_types,
    run_control,
)

from .support import write_plan

RUN_ID = "run-completion-1"


class RecordingPersistence:
    """A stand-in for the run's durable-write mutex that keeps its calls.

    The lock is real — the boundary takes it around every payload mutation and
    a fake that did not would hide a missing hold rather than expose it — while
    events and state writes are kept in order so a test can assert on what was
    recorded without reading files back.
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.states: list[dict[str, Any]] = []

    def append_event(self, path: Path, name: str, payload: dict[str, Any]) -> None:
        with self.lock:
            self.events.append((name, json.loads(json.dumps(payload, default=str))))

    def write_state(self, payload: dict[str, Any]) -> None:
        with self.lock:
            self.states.append(json.loads(json.dumps(payload, default=str)))


class FakeRunContext:
    """A :class:`run_completion_types.RunContext` built by hand rather than by a run.

    Only the members the completion pass reaches are populated, which is what
    the Protocol declares; the collaborators a given test does not exercise are
    left as ``None`` so reaching one is an ``AttributeError`` here instead of a
    silently tolerated call.
    """

    def __init__(self, *, run_dir: Path, event_path: Path) -> None:
        self.run_id = RUN_ID
        self.run_dir = run_dir
        self.event_path = event_path
        self.payload: dict[str, Any] = {}
        self.persistence = RecordingPersistence()
        self.progress = None
        self.guard_controller = None
        self.plan_cache = plans_snapshot.PlanSnapshotCache()
        self.verification_context = None
        self.commit_generation = None
        self.control_payload: dict[str, Any] = {}
        self.seen_external_command_ids: set[str] = set()
        self.commit_at_end_attempted = False
        self.review_appended = False
        self.final_snapshots: list[plans_models.PlanSnapshot] = []
        self.pauses: list[dict[str, Any]] = []

    def record_final_snapshot(self, snapshot: plans_models.PlanSnapshot) -> None:
        self.final_snapshots.append(snapshot)

    def pause(
        self,
        *,
        reason: str,
        message: str,
        details: dict[str, Any] | None,
    ) -> None:
        self.pauses.append({"reason": reason, "message": message, "details": details})


class FakeRunControls:
    """The listener seam, reduced to the state the completion pass reads."""

    def __init__(self) -> None:
        self.state = run_control.RunControlState()


class RecordingSoftFail:
    """A :class:`run_completion_types.SoftFailCommit` that records what it absorbed."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


class CompletionTestCase(unittest.TestCase):
    """A plan on disk, a fake context, and the arguments a pass needs."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_dir = Path(self._tmp.name)
        self.plan_dir = self.tmp_dir / "plan"
        self.run_dir = self.tmp_dir / "run"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.event_path = self.run_dir / events.EVENTS_FILE_NAME
        self.ctx = FakeRunContext(run_dir=self.run_dir, event_path=self.event_path)
        self.run_controls = FakeRunControls()
        self.run_control_lock = threading.RLock()
        self.soft_fail = RecordingSoftFail()

    def snapshot(self, statuses: tuple[str, ...]) -> plans_models.PlanSnapshot:
        write_plan(self.plan_dir, statuses)
        return plans_snapshot.inspect_plan(self.plan_dir)

    def args(self, **overrides: Any) -> argparse.Namespace:
        values: dict[str, Any] = {
            "state_dir": None,
            "review_harness": "codex",
            "max_repair_group_attempts": 2,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def complete(
        self,
        snapshot: plans_models.PlanSnapshot,
        **overrides: Any,
    ) -> run_completion_types.CompletionOutcome:
        kwargs: dict[str, Any] = {
            "args": self.args(),
            "cwd": self.tmp_dir,
            "commit_mode": None,
            "review_requested": False,
            "max_review_fix_cycles": 1,
            "allow_not_loop_ready": False,
            "review_guard_excludes": (),
            "review_guard_include_ignored": False,
            "run_controls": self.run_controls,
            "run_control_lock": self.run_control_lock,
            "wakeup": None,
            "soft_fail_commit": self.soft_fail,
        }
        kwargs.update(overrides)
        return run_completion.complete_plan(self.ctx, snapshot=snapshot, **kwargs)
