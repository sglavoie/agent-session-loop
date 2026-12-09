"""Live verification heartbeats and check round trips."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from agent_session_loop import (
    events,
    live_verification,
    run_persistence,
    run_reporting,
    verification_models,
)
from tests.harness_integration_base import FakeHarnessIntegrationBase

ASL_TEST_LANE = "integration"


class LiveVerificationPromotionTests(FakeHarnessIntegrationBase):
    def test_live_verification_displayed_finish_promotes_remaining_check(
        self,
    ) -> None:
        """Reverse completion order must not stop parallel heartbeats.

        The display slot goes to the most recently started check, so when that
        one finishes first the earlier-started command is still running and has
        to take over the slot; otherwise the check timer is blanked and
        `_record_heartbeat` goes silent while verification is still working.
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            event_path = tmp_dir / events.EVENTS_FILE_NAME
            state_path = tmp_dir / events.STATE_FILE_NAME
            payload = {
                "state_path": str(state_path),
                "active_turn": None,
                "active_verification": None,
            }
            live = live_verification._LiveVerification(
                event_path=event_path,
                payload=payload,
                progress=run_reporting._ProgressReporter(enabled=False),
                persistence=run_persistence._RunPersistence(),
                run_id="run-5",
                turn_index=1,
                session_id="1",
                session_label="1/1",
                total_sessions=1,
                check_count=3,
                check_names=("slow", "medium", "fast"),
                check_kinds=("command", "command", "command"),
                parallel=True,
                heartbeat_interval=60,
            )

            live.start()
            for index, name in ((0, "slow"), (1, "medium"), (2, "fast")):
                live.check_started(
                    check_index=index,
                    name=name,
                    kind="command",
                    argv=("python3",),
                    cwd=None,
                )

            # `fast` holds the display slot and retires first, while `slow` and
            # `medium` are still running.
            live.check_finished(
                check_index=2,
                name="fast",
                kind="command",
                role=verification_models.CHECK_ROLE_GATE,
                status="pass",
                duration_seconds=0.1,
                failure_reason=None,
                returncode=0,
            )
            active = json.loads(state_path.read_text(encoding="utf-8"))[
                "active_verification"
            ]
            self.assertEqual(1, active["current_check_index"])
            self.assertEqual("medium", active["current_check_name"])
            self.assertIsNotNone(active["current_check_started_at"])
            heartbeat = live._record_heartbeat()
            self.assertIsNotNone(heartbeat)
            self.assertEqual(1, heartbeat["check_index"])
            self.assertEqual("medium", heartbeat["name"])

            live.check_finished(
                check_index=1,
                name="medium",
                kind="command",
                role=verification_models.CHECK_ROLE_GATE,
                status="pass",
                duration_seconds=0.3,
                failure_reason=None,
                returncode=0,
            )
            active = json.loads(state_path.read_text(encoding="utf-8"))[
                "active_verification"
            ]
            self.assertEqual(0, active["current_check_index"])
            self.assertEqual("slow", active["current_check_name"])
            self.assertIsNotNone(active["current_check_started_at"])
            heartbeat = live._record_heartbeat()
            self.assertIsNotNone(heartbeat)
            self.assertEqual(0, heartbeat["check_index"])
            self.assertEqual("slow", heartbeat["name"])

            # Only the last active check clears the timer and silences
            # heartbeats.
            live.check_finished(
                check_index=0,
                name="slow",
                kind="command",
                role=verification_models.CHECK_ROLE_GATE,
                status="pass",
                duration_seconds=0.9,
                failure_reason=None,
                returncode=0,
            )
            active = json.loads(state_path.read_text(encoding="utf-8"))[
                "active_verification"
            ]
            self.assertEqual(0, active["current_check_index"])
            self.assertIsNone(active["current_check_started_at"])
            self.assertIsNone(live._record_heartbeat())

            live.finish(passed=True, passed_count=3, reason="ok")
