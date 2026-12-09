"""LiveTurnWakeupTests.

Split from tests/test_asl_control.py."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    control_signal,
    run_commit,
    turn_execution_constants,
)
from tests.asl_control_support import live_active_turn
from tests.support_asl_control_live_turn import LiveTurnClock


class LiveTurnWakeupTests(unittest.TestCase):
    """The poll thread drains on a wakeup and still keeps the 5s backstop."""

    class Clock(LiveTurnClock):
        """Clock whose ``wait`` returns early while the wakeup is set."""

        def __init__(self, wakeup: threading.Event, wake_after: float) -> None:
            super().__init__()
            self.wakeup = wakeup
            self.wake_after = wake_after

        def wait(self, delay: float) -> bool:
            self.waits.append(delay)
            if self.wakeup.is_set():
                self.now += min(self.wake_after, delay)
                return True
            self.now += delay
            return False

    def test_wakeup_polls_immediately_and_clears_the_event(self) -> None:
        wakeup = threading.Event()
        wakeup.set()
        clock = self.Clock(wakeup, wake_after=2.0)
        poll_times: list[float] = []
        set_at_poll: list[bool] = []
        live_turn: run_commit._LiveTurn

        def poll() -> None:
            poll_times.append(clock.now)
            set_at_poll.append(wakeup.is_set())
            if len(poll_times) == 2:
                live_turn._stop.set()

        live_turn = run_commit._LiveTurn(
            payload={},
            event_path=Path("/tmp/events.jsonl"),
            progress=mock.Mock(),
            active_turn=live_active_turn(),
            heartbeat_interval=30.0,
            poll_callback=poll,
            poll_interval=turn_execution_constants.LIVE_CONTROL_POLL_INTERVAL_SECONDS,
            monotonic=clock.monotonic,
            wait=clock.wait,
            wakeup=wakeup,
        )
        live_turn._heartbeat_loop()

        # First poll lands 2s in, on the wake, not at the 5s deadline; the
        # backstop then reschedules from the wake.
        self.assertEqual([2.0, 7.0], poll_times)
        self.assertEqual([False, False], set_at_poll)
        self.assertEqual([5.0, 5.0], clock.waits)

    def test_unsignalled_turn_still_polls_on_the_backstop_deadline(self) -> None:
        wakeup = threading.Event()
        clock = LiveTurnClock()
        poll_times: list[float] = []
        live_turn: run_commit._LiveTurn

        def poll() -> None:
            poll_times.append(clock.now)
            if len(poll_times) == 2:
                live_turn._stop.set()

        live_turn = run_commit._LiveTurn(
            payload={},
            event_path=Path("/tmp/events.jsonl"),
            progress=mock.Mock(),
            active_turn=live_active_turn(),
            heartbeat_interval=30.0,
            poll_callback=poll,
            poll_interval=turn_execution_constants.LIVE_CONTROL_POLL_INTERVAL_SECONDS,
            monotonic=clock.monotonic,
            wait=clock.wait,
            wakeup=wakeup,
        )
        live_turn._heartbeat_loop()

        self.assertEqual([5.0, 10.0], poll_times)

    def test_real_wakeup_drains_well_inside_the_backstop_interval(self) -> None:
        # End to end over the production transport: a producer's byte, the
        # runner's endpoint reader, and the poll thread it has to wake.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wakeup = threading.Event()
            polled = threading.Event()
            live_turn = run_commit._LiveTurn(
                payload={"state_path": str(tmp_dir / "state.json")},
                event_path=tmp_dir / "events.jsonl",
                progress=mock.Mock(),
                active_turn=live_active_turn(),
                heartbeat_interval=60.0,
                poll_callback=polled.set,
                poll_interval=turn_execution_constants.LIVE_CONTROL_POLL_INTERVAL_SECONDS,
                wakeup=wakeup,
            )
            with control_signal.open_wakeup_endpoint(tmp_dir, wakeup) as path:
                if path is None:
                    self.skipTest("this filesystem cannot host a wakeup FIFO")
                live_turn.start()
                self.addCleanup(live_turn.stop)
                started = time.monotonic()
                self.assertTrue(control_signal._deliver_wakeup(path).delivered)
                self.assertTrue(polled.wait(timeout=2.0))
            self.assertLess(
                time.monotonic() - started,
                turn_execution_constants.LIVE_CONTROL_POLL_INTERVAL_SECONDS,
            )

    def test_stop_wakes_the_poll_thread_without_a_wakeup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wakeup = threading.Event()
            live_turn = run_commit._LiveTurn(
                payload={"state_path": str(tmp_dir / "state.json")},
                event_path=tmp_dir / "events.jsonl",
                progress=mock.Mock(),
                active_turn=live_active_turn(),
                heartbeat_interval=60.0,
                poll_callback=lambda: None,
                poll_interval=turn_execution_constants.LIVE_CONTROL_POLL_INTERVAL_SECONDS,
                wakeup=wakeup,
            )
            live_turn.start()
            started = time.monotonic()
            live_turn.stop()

            self.assertLess(time.monotonic() - started, 2.0)
            self.assertFalse(live_turn._thread.is_alive())


if __name__ == "__main__":
    unittest.main()
