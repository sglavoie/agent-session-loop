"""Shared fixture for the `asl control --wait` tests."""

from __future__ import annotations

import argparse
import io
import json
import tempfile
import threading
import unittest
from collections.abc import Callable
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

from agent_session_loop import (
    control_queue,
    events,
    harnesses,
    run_control,
    run_coordination_control,
    run_coordination_control_drain,
    run_persistence,
    state,
)
from tests.support import (
    _write_live_lock_file,
    _write_state_payload,
    live_wakeup_endpoint,
    read_jsonl,
    write_plan,
)


class ControlCliWaitCase(unittest.TestCase):
    """Plan, state dir and helpers for driving `asl control --wait`."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.plan_dir = self.tmp / "plan"
        self.state_dir = self.tmp / "state"
        write_plan(self.plan_dir, ("pending", "pending"))
        self.event_path = (
            state.plan_state_dir(self.plan_dir, self.state_dir)
            / events.EVENTS_FILE_NAME
        )

    def args(self, **overrides) -> argparse.Namespace:
        namespace = {
            "plan_dir": str(self.plan_dir),
            "state_dir": str(self.state_dir),
            "json": True,
            "wait": False,
            "wait_timeout": None,
        }
        namespace.update(overrides)
        return argparse.Namespace(**namespace)

    def mark_run_active(self) -> None:
        """A live lock owned by this process, with a turn in flight."""
        endpoint, _ = self.enterContext(
            live_wakeup_endpoint(self.plan_dir, self.state_dir)
        )
        _write_live_lock_file(self.plan_dir, self.state_dir, wakeup_endpoint=endpoint)
        _write_state_payload(
            self.plan_dir,
            self.state_dir,
            {
                "ok": True,
                "paused": False,
                "run_id": "20260724T100000Z-1",
                "harness": "codex",
                "run_config": {"review_harness": None},
                "reason": "",
                "run_started_at": "2026-07-24T10:00:00+00:00",
                "run_finished_at": None,
                "duration_seconds": None,
                "active_turn": {
                    "run_id": "20260724T100000Z-1",
                    "turn_index": 1,
                    "session": 1,
                    "session_id": "1",
                    "started_at": "2026-07-24T10:00:00+00:00",
                    "elapsed_seconds": 3.0,
                    "idle_seconds": 1.0,
                },
                "active_verification": None,
            },
        )

    def mark_run_finalizing(self) -> None:
        """The last turn ended; the run is auditing itself and holds the lock."""
        state_path = (
            state.plan_state_dir(self.plan_dir, self.state_dir) / events.STATE_FILE_NAME
        )
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        payload["active_turn"] = None
        payload["active_finalization"] = {
            "run_id": "20260724T100000Z-1",
            "phase": "assurance-audit",
            "started_at": "2026-07-24T10:05:00+00:00",
            "elapsed_seconds": 92.0,
            "heartbeat_count": 3,
            "last_heartbeat_at": "2026-07-24T10:06:30+00:00",
            "cancellable": True,
        }
        state_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    def payload_from(self, handler, args) -> tuple[int, dict]:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            exit_code = handler(args)
        return exit_code, json.loads(buffer.getvalue())

    def queued_command_ids(self) -> list[str]:
        queue_path = control_queue.queue_path_for_plan(self.plan_dir, self.state_dir)
        if not queue_path.exists():
            return []
        return [record["id"] for record in read_jsonl(queue_path)]

    def run_control_actions(self) -> list[str]:
        if not self.event_path.exists():
            return []
        return [
            record["payload"]["action"]
            for record in read_jsonl(self.event_path)
            if record["name"] == events.RUN_CONTROL_EVENT
        ]

    def append_run_finished(self) -> None:
        """Stand in for the runner releasing the lock after its terminal work."""
        events.append_event(
            self.event_path,
            events.Event(
                events.RUN_FINISHED_EVENT,
                {"run_id": "20260724T100000Z-1", "reason": "stopped", "ok": True},
            ),
        )

    @contextmanager
    def background_runner(
        self,
        *,
        control_state: run_control.RunControlState | None = None,
        abort: harnesses.AbortSignal | None = None,
        after_drain: Callable[[], None] | None = None,
    ):
        """Drain the queue from another thread, like a live runner's poll.

        The real ``run_coordination_control_drain`` drain is used so
        the receipt the CLI tails is the one production writes.
        """
        stop = threading.Event()
        errors: list[BaseException] = []
        rc_state = (
            run_control.RunControlState(current_harness="codex")
            if control_state is None
            else control_state
        )
        payload: dict[str, object] = {
            "run_id": "20260724T100000Z-1",
            "control": run_coordination_control.initial_control_payload(),
            "harness": "codex",
        }
        control_payload = dict(payload["control"])  # type: ignore[arg-type]
        seen_ids: set[str] = set()

        def poll() -> None:
            try:
                while not stop.is_set():
                    result = (
                        run_coordination_control_drain.drain_external_control_queue(
                            plan_dir=self.plan_dir,
                            state_dir_arg=str(self.state_dir),
                            control_state=rc_state,
                            seen_ids=seen_ids,
                            payload=payload,
                            event_path=self.event_path,
                            control_payload=control_payload,
                            context=None,
                            persistence=run_persistence._RunPersistence(
                                write_state=False
                            ),
                            run_control_lock=threading.Lock(),
                            wakeup=None,
                            abort=abort,
                            mailbox_enabled=False,
                        )
                    )
                    if result.accepted and after_drain is not None:
                        after_drain()
                    stop.wait(0.02)
            except BaseException as error:  # surfaced on the main thread
                errors.append(error)

        thread = threading.Thread(target=poll, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=10)
        if errors:
            raise errors[0]
