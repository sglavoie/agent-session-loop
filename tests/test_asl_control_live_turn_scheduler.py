"""LiveTurnSchedulerTests.

Split from tests/test_asl_control.py."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from agent_session_loop import run_commit
from tests.asl_control_support import live_active_turn
from tests.support_asl_control_live_turn import LiveTurnClock


class LiveTurnSchedulerTests(unittest.TestCase):
    """Pin the monotonic scheduler without relying on wall-clock sleeps."""

    Clock = LiveTurnClock

    active_turn = staticmethod(live_active_turn)

    def test_polling_disabled_preserves_heartbeat_cadence_and_count(self) -> None:
        clock = self.Clock()
        progress = mock.Mock()
        live_turn = run_commit._LiveTurn(
            payload={},
            event_path=Path("/tmp/events.jsonl"),
            progress=progress,
            active_turn=self.active_turn(),
            heartbeat_interval=30.0,
            monotonic=clock.monotonic,
            wait=clock.wait,
        )
        heartbeat_times: list[float] = []

        def record_heartbeat() -> dict[str, float]:
            heartbeat_times.append(clock.now)
            if len(heartbeat_times) == 3:
                live_turn._stop.set()
            return {"at": clock.now}

        with mock.patch.object(
            live_turn,
            "_record_heartbeat",
            side_effect=record_heartbeat,
        ):
            live_turn._heartbeat_loop()

        self.assertEqual([30.0, 60.0, 90.0], heartbeat_times)
        self.assertEqual([30.0, 30.0, 30.0], clock.waits)
        self.assertEqual(3, progress.heartbeat.call_count)

    def test_long_poll_does_not_rebase_heartbeat_deadline(self) -> None:
        clock = self.Clock()
        progress = mock.Mock()
        poll_times: list[float] = []
        poll_observed_unlocked: list[bool] = []
        live_turn: run_commit._LiveTurn

        def poll() -> None:
            acquired = live_turn._lock.acquire(blocking=False)
            poll_observed_unlocked.append(acquired)
            if acquired:
                live_turn._lock.release()
            poll_times.append(clock.now)
            if len(poll_times) == 1:
                clock.now += 31.0

        live_turn = run_commit._LiveTurn(
            payload={},
            event_path=Path("/tmp/events.jsonl"),
            progress=progress,
            active_turn=self.active_turn(),
            heartbeat_interval=30.0,
            poll_callback=poll,
            poll_interval=5.0,
            monotonic=clock.monotonic,
            wait=clock.wait,
        )
        heartbeat_times: list[float] = []

        def record_heartbeat() -> dict[str, float]:
            heartbeat_times.append(clock.now)
            if len(heartbeat_times) == 2:
                live_turn._stop.set()
            return {"at": clock.now}

        with mock.patch.object(
            live_turn,
            "_record_heartbeat",
            side_effect=record_heartbeat,
        ):
            live_turn._heartbeat_loop()

        self.assertEqual([36.0, 60.0], heartbeat_times)
        self.assertEqual(5.0, poll_times[0])
        self.assertTrue(all(poll_observed_unlocked))
        self.assertEqual(2, progress.heartbeat.call_count)

    def test_a_failing_tick_never_ends_the_heartbeat_loop(self) -> None:
        # One OSError from a state write or a queue drain used to kill this
        # daemon thread, and with it stop/pause handling and hang sampling for
        # the rest of the turn.
        clock = self.Clock()
        progress = mock.Mock()
        poll_times: list[float] = []

        def poll() -> None:
            poll_times.append(clock.now)
            if len(poll_times) == 1:
                raise OSError(28, "No space left on device")

        live_turn = run_commit._LiveTurn(
            payload={},
            event_path=Path("/tmp/events.jsonl"),
            progress=progress,
            active_turn=self.active_turn(),
            heartbeat_interval=30.0,
            poll_callback=poll,
            poll_interval=10.0,
            monotonic=clock.monotonic,
            wait=clock.wait,
        )
        heartbeat_times: list[float] = []

        def record_heartbeat() -> dict[str, float]:
            heartbeat_times.append(clock.now)
            if len(heartbeat_times) == 1:
                raise OSError(5, "Input/output error")
            if len(heartbeat_times) == 3:
                live_turn._stop.set()
            return {"at": clock.now}

        stderr = io.StringIO()
        with (
            mock.patch.object(
                live_turn, "_record_heartbeat", side_effect=record_heartbeat
            ),
            redirect_stderr(stderr),
        ):
            live_turn._heartbeat_loop()

        self.assertEqual([30.0, 60.0, 90.0], heartbeat_times)
        self.assertEqual([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0], poll_times)
        self.assertEqual(2, progress.heartbeat.call_count)
        degraded = live_turn._active_turn["heartbeat_degraded"]
        self.assertEqual(2, degraded["failures"])
        self.assertEqual("heartbeat", degraded["last_step"])
        self.assertIn("Input/output error", degraded["last_error"])
        # Announced once, not once per failing tick.
        self.assertEqual(1, stderr.getvalue().count("step failed"))

    def test_finish_waits_for_overlapping_poll_before_clearing_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            clock = self.Clock()
            callback_started = threading.Event()
            release_callback = threading.Event()
            finish_done = threading.Event()
            payload: dict[str, object] = {
                "state_path": str(tmp_dir / "state.json"),
                "active_turn": None,
                "callback_state": "pending",
            }

            def poll() -> None:
                callback_started.set()
                release_callback.wait()
                payload["callback_state"] = "complete"

            live_turn = run_commit._LiveTurn(
                payload=payload,
                event_path=tmp_dir / "events.jsonl",
                progress=mock.Mock(),
                active_turn=self.active_turn(),
                heartbeat_interval=30.0,
                poll_callback=poll,
                poll_interval=5.0,
                monotonic=clock.monotonic,
                wait=clock.wait,
            )
            live_turn.start()
            self.assertTrue(callback_started.wait(timeout=2))

            def finish() -> None:
                live_turn.finish(datetime(2026, 7, 24, 12, 1, tzinfo=UTC))
                finish_done.set()

            finish_thread = threading.Thread(target=finish)
            finish_thread.start()
            self.assertTrue(live_turn._stop.wait(timeout=2))
            self.assertFalse(finish_done.is_set())
            self.assertIsInstance(payload["active_turn"], dict)

            release_callback.set()
            finish_thread.join(timeout=2)

            self.assertFalse(finish_thread.is_alive())
            self.assertTrue(finish_done.is_set())
            self.assertEqual("complete", payload["callback_state"])
            self.assertIsNone(payload["active_turn"])
            persisted = json.loads(
                Path(str(payload["state_path"])).read_text(encoding="utf-8")
            )
            self.assertEqual("complete", persisted["callback_state"])
            self.assertIsNone(persisted["active_turn"])


if __name__ == "__main__":
    unittest.main()
