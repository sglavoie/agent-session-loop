"""Deadline rebasing and mailbox change-token reply tests."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import tests.reply_flow_support as rfs
from agent_session_loop import (
    events,
    mailbox,
    mailbox_leases,
    mailbox_models,
    mailbox_snapshot,
    mailbox_vocabulary,
    run_coordination_mailbox_wait,
    run_coordination_wait_models,
    run_coordination_wait_record,
    run_coordination_wait_state,
    run_persistence,
)
from tests.support import read_jsonl

ASL_TEST_LANE = "integration"


class MailboxRebaseFlowTests(rfs.ReplyResumeFlowCase):
    """Rebase thresholds and change tokens."""

    def test_subthreshold_jitter_triggers_no_rebase_and_no_state_write(
        self,
    ) -> None:
        question_id = "00000000-0000-0000-0000-000000000043"
        question = mailbox_models.MailboxMessage(
            seq=1,
            id=question_id,
            kind=mailbox_vocabulary.KIND_QUESTION,
            created_at="2026-07-24T12:00:00+00:00",
            text="Which option?",
        )
        view = mailbox_snapshot.MailboxView(
            mailbox_path=Path("/tmp/mailbox.jsonl"),
            messages=(question,),
            last_seq=1,
        )
        # Base equals hard so the loop never probes the lease: the only
        # state write a rebase could cause is the one under test.
        settings = run_coordination_wait_models.MailboxWaitSettings(
            base_seconds=4.0,
            lease_extension_seconds=2.0,
            unsupervised_ceiling_seconds=4.0,
            poll_seconds=1.0,
            io_grace_seconds=1.0,
        )
        epoch = datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)
        waiting = run_coordination_wait_record.waiting_for_reply_payload(
            question_id=question_id,
            session_id="9",
            turn_index=3,
            started_at=epoch,
            base_deadline=epoch + timedelta(seconds=settings.base_seconds),
            unsupervised_deadline_at=epoch
            + timedelta(seconds=settings.unsupervised_ceiling_seconds),
            unsupervised_ceiling_seconds=(settings.unsupervised_ceiling_seconds),
            last_lease_activity_at=None,
        )
        payload = {"run_id": "run-1", "waiting_for_reply": dict(waiting)}
        now = [0.0]
        wall_jump = [0.0]

        def monotonic() -> float:
            return now[0]

        def wall_clock() -> datetime:
            return epoch + timedelta(seconds=now[0] + wall_jump[0])

        def sleep(seconds: float) -> None:
            now[0] += seconds
            if wall_jump[0] == 0.0:
                wall_jump[0] = 1.0

        with (
            mock.patch.object(
                mailbox,
                "mailbox_change_token",
                return_value=(1, 2, 3, 4),
            ),
            mock.patch.object(
                mailbox,
                "read_mailbox",
                return_value=view,
            ),
            mock.patch.object(
                run_persistence,
                "_write_state_payload",
            ) as write_state,
        ):
            result = run_coordination_mailbox_wait.wait_for_mailbox_reply(
                plan_dir=Path("/tmp/plan"),
                state_dir_arg=None,
                payload=payload,
                question_id=question_id,
                run_id="RUN-TEST",
                settings=settings,
                persistence=run_persistence._RunPersistence(append_events=False),
                started_monotonic=0.0,
                monotonic=monotonic,
                sleep=sleep,
                wall_clock=wall_clock,
            )

        self.assertEqual("timeout", result.reason)
        self.assertIsNone(result.suspend_skew_seconds)
        self.assertEqual(waiting, payload["waiting_for_reply"])
        write_state.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp:
            event_path = Path(tmp) / events.EVENTS_FILE_NAME
            run_coordination_wait_state.clear_waiting_for_reply(
                event_path,
                payload,
                reason=result.reason,
                pending_outbox=result.pending_outbox,
                suspend_skew_seconds=result.suspend_skew_seconds,
                persistence=run_persistence._RunPersistence(write_state=False),
            )
            [cleared_event] = read_jsonl(event_path)
        self.assertNotIn(
            "suspend_skew_seconds",
            cleared_event["payload"],
        )

    def test_rebase_waiting_deadlines_skips_when_question_id_mismatches(
        self,
    ) -> None:
        epoch = datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)
        waiting = {
            "question_id": "question-owned-by-another-wait",
            "base_deadline": "2026-07-24T12:04:00+00:00",
            "unsupervised_deadline_at": "2026-07-24T12:20:00+00:00",
        }
        payload = {"waiting_for_reply": dict(waiting)}

        with mock.patch.object(
            run_persistence,
            "_write_state_payload",
        ) as write_state:
            run_coordination_wait_state.rebase_waiting_deadlines(
                payload,
                question_id="question-this-wait-expected",
                base_deadline=epoch + timedelta(hours=8, minutes=4),
                unsupervised_deadline_at=epoch + timedelta(hours=8, minutes=20),
                persistence=run_persistence._RunPersistence(),
            )

        self.assertEqual(waiting, payload["waiting_for_reply"])
        write_state.assert_not_called()

    def test_mailbox_reply_wait_reparses_only_after_change_token(self) -> None:
        question_id = "00000000-0000-0000-0000-000000000016"
        question = mailbox_models.MailboxMessage(
            seq=1,
            id=question_id,
            kind=mailbox_vocabulary.KIND_QUESTION,
            created_at="2026-07-24T12:00:00+00:00",
            text="Which option?",
        )
        reply = mailbox_models.MailboxMessage(
            seq=2,
            id="00000000-0000-0000-0000-000000000017",
            kind=mailbox_vocabulary.KIND_REPLY,
            created_at="2026-07-24T12:00:01+00:00",
            text="Option A",
            to=question_id,
        )
        mailbox_path = Path("/tmp/mailbox.jsonl")
        waiting_view = mailbox_snapshot.MailboxView(
            mailbox_path=mailbox_path,
            messages=(question,),
            last_seq=1,
        )
        replied_view = mailbox_snapshot.MailboxView(
            mailbox_path=mailbox_path,
            messages=(question, reply),
            last_seq=2,
        )
        lease = mailbox_models.MailboxLeaseView(
            lease_path=Path("/tmp/mailbox-lease.json"),
            lease=mailbox_models.MailboxLease(
                supervisor_id="00000000-0000-0000-0000-000000000018",
                updated_at="2026-07-24T12:00:00+00:00",
            ),
            fresh=True,
        )
        settings = run_coordination_wait_models.MailboxWaitSettings(
            base_seconds=4.0,
            lease_extension_seconds=2.0,
            unsupervised_ceiling_seconds=20.0,
            poll_seconds=1.0,
            io_grace_seconds=1.0,
        )
        now = [0.0]
        sleeps: list[float] = []
        unchanged_token = (1, 2, 1, 3)
        changed_token = (1, 2, 2, 4)

        def monotonic() -> float:
            return now[0]

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        with (
            mock.patch.object(
                mailbox,
                "mailbox_change_token",
                side_effect=[
                    unchanged_token,
                    unchanged_token,
                    changed_token,
                ],
            ),
            mock.patch.object(
                mailbox,
                "read_mailbox",
                side_effect=[waiting_view, replied_view],
            ) as read,
            mock.patch.object(
                mailbox_leases,
                "read_lease",
                return_value=lease,
            ),
        ):
            result = run_coordination_mailbox_wait.wait_for_mailbox_reply(
                plan_dir=Path("/tmp/plan"),
                state_dir_arg=None,
                payload={},
                question_id=question_id,
                run_id="RUN-TEST",
                settings=settings,
                persistence=run_persistence._RunPersistence(
                    write_state=False,
                    append_events=False,
                ),
                started_monotonic=0.0,
                monotonic=monotonic,
                sleep=sleep,
            )

        self.assertEqual(reply, result.reply)
        self.assertEqual("reply", result.reason)
        self.assertEqual(0, result.pending_outbox)
        self.assertEqual(2, read.call_count)
        self.assertEqual([1.0, 1.0], sleeps)


if __name__ == "__main__":
    unittest.main()
