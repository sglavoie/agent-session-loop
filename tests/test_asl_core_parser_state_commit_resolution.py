"""Commit-time supervision-end resolution and the closure reserve.

Split from tests/test_asl_core.py."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    mailbox,
    mailbox_appenders,
    mailbox_constants,
    mailbox_models,
    mailbox_rendering,
    mailbox_validation,
    mailbox_vocabulary,
)
from tests.asl_core_support import ParserAndStateTestsBase
from tests.support import (
    write_plan,
)


class ParserAndStateTests(ParserAndStateTestsBase):
    def test_supervision_end_outcome_can_be_resolved_at_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))

            appended = mailbox_appenders.append_supervision_end(
                plan_dir,
                "supervision ended: complete",
                outcome=mailbox_vocabulary.SUPERVISION_OUTCOME_COMPLETE,
                supervision_id=mailbox_validation.new_supervision_id(),
                state_dir=state_dir,
                resolve_at_commit=lambda: (
                    mailbox_vocabulary.SUPERVISION_OUTCOME_ERROR,
                    "supervision ended: error - SIGTERM",
                ),
            )

            self.assertEqual(
                mailbox_vocabulary.SUPERVISION_OUTCOME_ERROR,
                appended.supervision_outcome,
            )
            self.assertEqual("supervision ended: error - SIGTERM", appended.text)
            view = mailbox.read_mailbox(plan_dir, state_dir=state_dir)
            self.assertEqual((), view.rejected)
            self.assertEqual(appended, view.latest_supervision_end)

    def test_commit_time_resolution_keeps_the_record_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            message_id = "00000000-0000-4000-8000-00000000000a"
            created_at = "0001-01-01T00:00:00+00:00"

            appended = mailbox_appenders.append_supervision_end(
                plan_dir,
                "supervision ended: complete",
                outcome=mailbox_vocabulary.SUPERVISION_OUTCOME_COMPLETE,
                state_dir=state_dir,
                message_id=message_id,
                created_at=created_at,
                resolve_at_commit=lambda: (
                    mailbox_vocabulary.SUPERVISION_OUTCOME_ERROR,
                    "supervision ended: error - SIGINT",
                ),
            )

            self.assertEqual(message_id, appended.id)
            self.assertEqual(created_at, appended.created_at)

    def test_commit_time_resolution_is_validated_like_any_append(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))

            with self.assertRaises(mailbox_models.MailboxError) as raised:
                mailbox_appenders.append_supervision_end(
                    plan_dir,
                    "supervision ended: complete",
                    outcome=mailbox_vocabulary.SUPERVISION_OUTCOME_COMPLETE,
                    state_dir=state_dir,
                    resolve_at_commit=lambda: ("not-an-outcome", "late text"),
                )

            self.assertEqual(
                mailbox_constants.REJECT_INVALID_SUPERVISION_OUTCOME,
                raised.exception.reason,
            )
            self.assertEqual(
                (),
                mailbox.read_mailbox(plan_dir, state_dir=state_dir).messages,
            )

    def test_resolution_that_moves_at_the_write_is_rolled_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            written: list[int] = []
            real_write = mailbox.os.write

            def writing(fd: int, data: bytes) -> int:
                # The resolution moves inside the write itself, the seam no
                # pre-write decision can observe.
                if b'"kind":"supervision-end"' in data:
                    written.append(fd)
                return real_write(fd, data)

            def resolve() -> tuple:
                if written:
                    return (
                        mailbox_vocabulary.SUPERVISION_OUTCOME_ERROR,
                        "supervision ended: error - SIGTERM",
                    )
                return (
                    mailbox_vocabulary.SUPERVISION_OUTCOME_COMPLETE,
                    "supervision ended: complete",
                )

            with mock.patch.object(mailbox.os, "write", writing):
                appended = mailbox_appenders.append_supervision_end(
                    plan_dir,
                    "supervision ended: complete",
                    outcome=mailbox_vocabulary.SUPERVISION_OUTCOME_COMPLETE,
                    supervision_id=mailbox_validation.new_supervision_id(),
                    state_dir=state_dir,
                    resolve_at_commit=resolve,
                )

            self.assertEqual(
                mailbox_vocabulary.SUPERVISION_OUTCOME_ERROR,
                appended.supervision_outcome,
            )
            self.assertEqual("supervision ended: error - SIGTERM", appended.text)
            view = mailbox.read_mailbox(plan_dir, state_dir=state_dir)
            self.assertEqual((), view.rejected)
            self.assertEqual((appended,), view.messages)
            self.assertEqual(2, len(written))

    def test_resolution_that_moves_at_the_sync_is_rolled_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            synced: list[int] = []
            real_fullsync = mailbox.durability.fullsync

            def fullsync(fd: int) -> None:
                # The resolution moves inside the durability barrier, after the
                # bytes are written and after every decision that precedes it.
                synced.append(fd)
                real_fullsync(fd)

            def resolve() -> tuple:
                if synced:
                    return (
                        mailbox_vocabulary.SUPERVISION_OUTCOME_ERROR,
                        "supervision ended: error - SIGTERM",
                    )
                return (
                    mailbox_vocabulary.SUPERVISION_OUTCOME_COMPLETE,
                    "supervision ended: complete",
                )

            with mock.patch.object(mailbox.durability, "fullsync", fullsync):
                appended = mailbox_appenders.append_supervision_end(
                    plan_dir,
                    "supervision ended: complete",
                    outcome=mailbox_vocabulary.SUPERVISION_OUTCOME_COMPLETE,
                    supervision_id=mailbox_validation.new_supervision_id(),
                    state_dir=state_dir,
                    resolve_at_commit=resolve,
                )

            self.assertEqual(
                mailbox_vocabulary.SUPERVISION_OUTCOME_ERROR,
                appended.supervision_outcome,
            )
            self.assertEqual("supervision ended: error - SIGTERM", appended.text)
            view = mailbox.read_mailbox(plan_dir, state_dir=state_dir)
            self.assertEqual((), view.rejected)
            self.assertEqual((appended,), view.messages)
            # The corrected line clears its own barrier rather than riding out
            # the lock unsynced.
            self.assertEqual(2, len(synced))

    def test_resolution_that_never_settles_still_writes_one_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            calls: list[int] = []

            def resolve() -> tuple:
                calls.append(len(calls))
                return (
                    mailbox_vocabulary.SUPERVISION_OUTCOME_ERROR,
                    f"supervision ended: error - {len(calls)}",
                )

            appended = mailbox_appenders.append_supervision_end(
                plan_dir,
                "supervision ended: complete",
                outcome=mailbox_vocabulary.SUPERVISION_OUTCOME_COMPLETE,
                state_dir=state_dir,
                resolve_at_commit=resolve,
            )

            view = mailbox.read_mailbox(plan_dir, state_dir=state_dir)
            self.assertEqual((), view.rejected)
            self.assertEqual((appended,), view.messages)

    def test_message_json_renders_supervision_end_outcome_as_ascii_json(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            message = mailbox_appenders.append_supervision_end(
                plan_dir,
                "reason=terminé",
                outcome=mailbox_vocabulary.SUPERVISION_OUTCOME_PAUSED,
                state_dir=state_dir,
            )

            rendered = mailbox_rendering.message_json(message)

            self.assertTrue(rendered.isascii())
            self.assertNotIn("\n", rendered)
            self.assertEqual(
                {
                    "id": message.id,
                    "seq": message.seq,
                    "text": "reason=terminé",
                    "outcome": mailbox_vocabulary.SUPERVISION_OUTCOME_PAUSED,
                },
                json.loads(rendered),
            )
