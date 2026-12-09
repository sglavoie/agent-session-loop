"""Live verification finish, shutdown and interrupt behavior."""

from __future__ import annotations

import io
import json
import tempfile
import threading
from contextlib import redirect_stderr
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    events,
    live_verification,
    run_persistence,
    run_reporting,
    verification_models,
)
from tests.harness_integration_base import FakeHarnessIntegrationBase
from tests.support import (
    read_jsonl,
    wait_until,
)

ASL_TEST_LANE = "integration"


class LiveVerificationFinishTests(FakeHarnessIntegrationBase):
    def test_live_verification_finish_drops_late_check_callbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            event_path = tmp_dir / events.EVENTS_FILE_NAME
            state_path = tmp_dir / events.STATE_FILE_NAME
            payload = {
                "state_path": str(state_path),
                "active_turn": None,
                "active_verification": None,
            }
            progress = run_reporting._ProgressReporter(enabled=True)
            stderr = io.StringIO()
            live = live_verification._LiveVerification(
                event_path=event_path,
                payload=payload,
                progress=progress,
                persistence=run_persistence._RunPersistence(),
                run_id="run-6",
                turn_index=1,
                session_id="1",
                session_label="1/1",
                total_sessions=1,
                check_count=2,
                check_names=("first", "second"),
                check_kinds=("command", "command"),
                parallel=True,
                heartbeat_interval=60,
            )

            with redirect_stderr(stderr):
                live.start()
                live.check_started(
                    check_index=0,
                    name="first",
                    kind="command",
                    argv=("python3",),
                    cwd=None,
                )
                live.finish(passed=False, passed_count=0, reason="interrupted")
                event_count_at_finish = len(read_jsonl(event_path))

                # Late callbacks from checks the interrupt abandoned.
                live.check_finished(
                    check_index=0,
                    name="first",
                    kind="command",
                    role=verification_models.CHECK_ROLE_GATE,
                    status="pass",
                    duration_seconds=1.0,
                    failure_reason=None,
                    returncode=0,
                )
                live.check_started(
                    check_index=1,
                    name="second",
                    kind="command",
                    argv=("python3",),
                    cwd=None,
                )
                self.assertIsNone(live._record_heartbeat())

            self.assertEqual(event_count_at_finish, len(read_jsonl(event_path)))
            self.assertEqual(
                events.VERIFICATION_FINISHED_EVENT,
                read_jsonl(event_path)[-1]["name"],
            )
            self.assertIsNone(
                json.loads(state_path.read_text(encoding="utf-8"))[
                    "active_verification"
                ]
            )
            stderr_text = stderr.getvalue()
            self.assertNotIn("verification check 1/2 finished", stderr_text)
            self.assertNotIn("verification check 2/2 started", stderr_text)

    def test_live_verification_callback_during_heartbeat_shutdown_is_inert(
        self,
    ) -> None:
        """A callback landing while `finish` joins the heartbeat thread is inert.

        `finish` claims the terminal transition before the join, so a worker
        callback that arrives during that wait can neither append a check event
        nor resurrect `active_verification`. The heartbeat thread is parked
        inside its own progress write, which holds `finish` in its shutdown for
        as long as the test needs.
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            event_path = tmp_dir / events.EVENTS_FILE_NAME
            state_path = tmp_dir / events.STATE_FILE_NAME
            progress = run_reporting._ProgressReporter(enabled=True)
            stderr = io.StringIO()
            live = live_verification._LiveVerification(
                event_path=event_path,
                payload={
                    "state_path": str(state_path),
                    "active_turn": None,
                    "active_verification": None,
                },
                progress=progress,
                persistence=run_persistence._RunPersistence(),
                run_id="run-8",
                turn_index=1,
                session_id="1",
                session_label="1/1",
                total_sessions=1,
                check_count=2,
                check_names=("first", "second"),
                check_kinds=("command", "command"),
                parallel=True,
                heartbeat_interval=0.01,
            )

            parked = threading.Event()
            release = threading.Event()
            emit_heartbeat = progress.verification_heartbeat

            def parked_heartbeat(heartbeat: dict[str, Any]) -> None:
                parked.set()
                release.wait(timeout=30)
                emit_heartbeat(heartbeat)

            finisher = threading.Thread(
                target=lambda: live.finish(
                    passed=False, passed_count=0, reason="interrupted"
                )
            )
            with (
                redirect_stderr(stderr),
                mock.patch.object(progress, "verification_heartbeat", parked_heartbeat),
            ):
                live.start()
                live.check_started(
                    check_index=0,
                    name="first",
                    kind="command",
                    argv=("python3",),
                    cwd=None,
                )
                wait_until(parked.is_set)
                finisher.start()
                try:
                    # `finish` sets the stop flag on its way into the heartbeat
                    # join, and the parked heartbeat holds the progress lock,
                    # so it provably has not returned when this callback lands.
                    wait_until(live._stop.is_set)
                    self.assertTrue(finisher.is_alive())
                    live.check_finished(
                        check_index=0,
                        name="first",
                        kind="command",
                        role=verification_models.CHECK_ROLE_GATE,
                        status="pass",
                        duration_seconds=1.0,
                        failure_reason=None,
                        returncode=0,
                    )
                finally:
                    release.set()
                    finisher.join(timeout=30)
            self.assertFalse(finisher.is_alive())

            self.assertEqual(
                [
                    events.VERIFICATION_STARTED_EVENT,
                    events.VERIFICATION_CHECK_STARTED_EVENT,
                    events.VERIFICATION_HEARTBEAT_EVENT,
                    events.VERIFICATION_FINISHED_EVENT,
                ],
                [record["name"] for record in read_jsonl(event_path)],
            )
            self.assertIsNone(
                json.loads(state_path.read_text(encoding="utf-8"))[
                    "active_verification"
                ]
            )
            stderr_lines = [
                line for line in stderr.getvalue().splitlines() if line.strip()
            ]
            self.assertNotIn("verification check 1/2 finished", stderr.getvalue())
            self.assertIn("verification failed for session 1/1", stderr_lines[-1])

    def test_live_verification_finish_waits_for_stalled_check_progress(
        self,
    ) -> None:
        """A callback stalled mid-write cannot print behind the terminal line.

        The callback passes its lifecycle check and stalls before its progress
        line reaches stderr, then `finish` runs to completion in that window.
        The terminal message has to queue behind the stalled write instead of
        racing ahead of it.
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            event_path = tmp_dir / events.EVENTS_FILE_NAME
            state_path = tmp_dir / events.STATE_FILE_NAME
            progress = run_reporting._ProgressReporter(enabled=True)
            stderr = io.StringIO()
            live = live_verification._LiveVerification(
                event_path=event_path,
                payload={
                    "state_path": str(state_path),
                    "active_turn": None,
                    "active_verification": None,
                },
                progress=progress,
                persistence=run_persistence._RunPersistence(),
                run_id="run-9",
                turn_index=1,
                session_id="1",
                session_label="1/1",
                total_sessions=1,
                check_count=2,
                check_names=("first", "second"),
                check_kinds=("command", "command"),
                parallel=True,
                heartbeat_interval=60,
            )

            parked = threading.Event()
            release = threading.Event()
            emit_check_finished = progress.verification_check_finished

            def parked_check_finished(check: dict[str, Any]) -> None:
                parked.set()
                release.wait(timeout=30)
                emit_check_finished(check)

            worker = threading.Thread(
                target=lambda: live.check_finished(
                    check_index=0,
                    name="first",
                    kind="command",
                    role=verification_models.CHECK_ROLE_GATE,
                    status="pass",
                    duration_seconds=1.0,
                    failure_reason=None,
                    returncode=0,
                )
            )
            finisher = threading.Thread(
                target=lambda: live.finish(
                    passed=False, passed_count=0, reason="interrupted"
                )
            )
            with (
                redirect_stderr(stderr),
                mock.patch.object(
                    progress, "verification_check_finished", parked_check_finished
                ),
            ):
                live.start()
                live.check_started(
                    check_index=0,
                    name="first",
                    kind="command",
                    argv=("python3",),
                    cwd=None,
                )
                worker.start()
                try:
                    wait_until(parked.is_set)
                    finisher.start()
                    # The terminal event is durable before the terminal
                    # message is written, so `finish` is now past its
                    # lifecycle block and can only be waiting for the stalled
                    # write to release the output.
                    wait_until(
                        lambda: (
                            read_jsonl(event_path)[-1]["name"]
                            == events.VERIFICATION_FINISHED_EVENT
                        )
                    )
                    self.assertTrue(finisher.is_alive())
                finally:
                    release.set()
                    worker.join(timeout=30)
                    finisher.join(timeout=30)
            self.assertFalse(worker.is_alive())
            self.assertFalse(finisher.is_alive())

            self.assertEqual(
                [
                    events.VERIFICATION_STARTED_EVENT,
                    events.VERIFICATION_CHECK_STARTED_EVENT,
                    events.VERIFICATION_CHECK_FINISHED_EVENT,
                    events.VERIFICATION_FINISHED_EVENT,
                ],
                [record["name"] for record in read_jsonl(event_path)],
            )
            stderr_lines = [
                line for line in stderr.getvalue().splitlines() if line.strip()
            ]
            self.assertIn("verification check 1/2 finished", stderr_lines[-2])
            self.assertIn("verification failed for session 1/1", stderr_lines[-1])
