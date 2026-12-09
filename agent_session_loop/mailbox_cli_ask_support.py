"""Question lookup and abandoned-wait cleanup for the ``ask`` command."""

from __future__ import annotations

import contextlib
from pathlib import Path

from . import (
    mailbox_constants,
    mailbox_models,
    mailbox_snapshot,
    mailbox_vocabulary,
    mailbox_waits,
)


def question_from_view(
    view: mailbox_snapshot.MailboxView,
    question_id: str,
) -> mailbox_models.MailboxMessage:
    question = next(
        (
            message
            for message in view.messages
            if message.kind == mailbox_vocabulary.KIND_QUESTION
            and message.id == question_id
        ),
        None,
    )
    if question is None:
        raise mailbox_models.MailboxError(
            mailbox_constants.REJECT_QUESTION_NOT_FOUND,
            question_id,
            path=view.mailbox_path,
        )
    return question


def end_abandoned_wait(
    plan_dir: str | Path,
    question_id: str,
    wait_id: str,
    *,
    state_dir: str | Path | None,
) -> None:
    """Best-effort close of a wait this asker leaves by raising.

    An interrupt or a mailbox failure mid-wait otherwise leaves the question
    waiting for an asker that has stopped listening: ``asl inbox reply`` would
    accept an answer no one consumes and ``--wait-consumed`` would hang on it.
    An answer that already arrived is left unconsumed rather than receipted,
    because this asker never reported it; ``ask --question-id --wait`` opens a
    fresh wait to collect it.
    """
    with contextlib.suppress(OSError, mailbox_models.MailboxError):
        mailbox_waits.finish_wait(
            plan_dir,
            question_id,
            wait_id,
            reason=mailbox_vocabulary.WAIT_END_REASON_ERROR,
            state_dir=state_dir,
            consume_closure=False,
        )
