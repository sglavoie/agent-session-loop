"""Mailbox activation and next-turn guidance delivery for a run's prompts.

Split from :mod:`agent_session_loop.run_selection`, which re-exports these
names for its callers. Mailbox failures never abort a run: they degrade to an
inactive state or an empty guidance snapshot.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import (
    events,
    mailbox,
    mailbox_appenders,
    mailbox_constants,
    mailbox_cursors,
    mailbox_leases,
    mailbox_models,
    mailbox_vocabulary,
)

#: How a guidance-delivery receipt reaches the run's durable event log.
#:
#: Declared as a callback rather than as the run's persistence handle so this
#: module never depends on the type the run loop owns. The run serializes its
#: own event appends behind its lock; this module supplies the path, the event
#: name, and the payload, and nothing else.
GuidanceEventAppender = Callable[[Path, str, dict[str, Any]], None]


def _no_mailbox(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "no_mailbox", False))


def _mailbox_activation_payload(
    args: argparse.Namespace,
    plan_dir: str | Path,
) -> dict[str, Any]:
    """Resolve mailbox activation without making mailbox failures fatal."""
    state_dir_arg = getattr(args, "state_dir", None)
    mailbox_path = mailbox_cursors.mailbox_path_for_plan(plan_dir, state_dir_arg)
    lease_path = mailbox_cursors.lease_path_for_plan(plan_dir, state_dir_arg)
    disabled = _no_mailbox(args)
    mailbox_present = False if disabled else mailbox_path.exists()
    lease_fresh = False
    lease_reason: str | None = None
    error: str | None = None

    if not disabled:
        try:
            lease = mailbox_leases.read_lease(plan_dir, state_dir=state_dir_arg)
        except (OSError, mailbox_models.MailboxError) as exc:
            lease_reason = (
                exc.reason
                if isinstance(exc, mailbox_models.MailboxError)
                else mailbox_constants.ERROR_LEASE_READ
            )
            error = str(exc)
        else:
            lease_fresh = lease.fresh
            lease_reason = lease.reason

    if disabled:
        enabled = False
        reason = "disabled-by-flag"
    elif mailbox_present:
        enabled = True
        reason = "mailbox-present"
    elif lease_fresh:
        enabled = True
        reason = "fresh-lease"
    else:
        enabled = False
        reason = "inactive"

    return {
        "enabled": enabled,
        "reason": reason,
        "disabled_by_flag": disabled,
        "mailbox_path": str(mailbox_path),
        "mailbox_present": mailbox_present,
        "lease_path": str(lease_path),
        "lease_fresh": lease_fresh,
        "lease_reason": lease_reason,
        "error": error,
    }


def _pending_guidance_snapshot(
    *,
    enabled: bool,
    plan_dir: str | Path,
    state_dir_arg: str | Path | None,
) -> tuple[mailbox_models.MailboxMessage, ...]:
    """Return pending guidance for one prompt, degrading to an empty snapshot."""
    if not enabled:
        return ()
    try:
        return mailbox.pending_guidance(plan_dir, state_dir=state_dir_arg)
    except OSError, mailbox_models.MailboxError:
        return ()


def _record_next_turn_guidance_delivery(
    *,
    plan_dir: str | Path,
    state_dir_arg: str | Path | None,
    event_path: Path,
    append_event: GuidanceEventAppender,
    pending_guidance: Sequence[mailbox_models.MailboxMessage],
    harness: str,
    run_id: str,
    session_id: str,
    turn_index: int,
) -> None:
    """Record guidance carried into a turn whose prompt has just been accepted.

    Only for a harness with no same-turn channel at all. There, the prompt is
    not a fallback for a failed steer — it is the delivery mechanism, and the
    process starting with that prompt in hand is the strongest evidence such a
    harness can produce. Recording it is what turns an indefinitely queued
    record into a receipt naming the turn that received it.

    For every other harness this is never called: their ledger already carries
    the live attempt's own verdict, and adding a next-turn receipt beside it
    would claim two deliveries of one record.

    The run's own serialized event append arrives as ``append_event`` rather
    than as the persistence object that owns it, so recording a receipt needs
    nothing from the run loop but a path and a callable.

    Best effort throughout. A ledger that cannot take these records leaves the
    guidance deliverable, which the next turn's prompt will carry again.
    """
    for message in pending_guidance:
        try:
            record = mailbox_appenders.append_guidance_delivery(
                plan_dir,
                message.id,
                delivery_state=mailbox_vocabulary.GUIDANCE_STATE_DELIVERED_NEXT_TURN,
                delivery_reason=mailbox_vocabulary.GUIDANCE_REASON_DELIVERED,
                channel=mailbox_vocabulary.GUIDANCE_CHANNEL_NEXT_TURN,
                run_id=run_id,
                session_id=session_id,
                turn_index=turn_index,
                harness=harness,
                state_dir=state_dir_arg,
            )
        except OSError, mailbox_models.MailboxError:
            return
        append_event(
            event_path,
            events.MAILBOX_EVENT,
            {
                "action": events.MAILBOX_ACTION_GUIDANCE_DELIVERED,
                **mailbox_appenders.guidance_delivery_event_payload(record),
            },
        )
