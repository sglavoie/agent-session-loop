"""One path for every launch, reply, and paused resume, whoever asked.

Starting a run or answering a question used to be done differently depending
on who asked: some routes admitted through the durable journal, others through
a dict that died with the process, and settled against rules of their own --
one of which marked a resume ``consumed`` the moment the plan stopped being
paused, which is a fact about the plan rather than about the operator's reply.

This module is that one path. Every surface calls :func:`perform`, and what a
request gets is therefore the same whoever sent it:

* **The same durable admission.** One journal, one ``flock``, one row per
  idempotency key. A client that loses its answer and retries gets the first
  attempt's record back rather than a second process, and so does one that
  reconnects -- across processes, because the record is a file.
* **The same freshness refusals.** A caller that read a snapshot proves it with
  an action token and is refused when the plan has moved under it. A caller
  that read none still cannot act on a run or a question it named that is no
  longer there: naming a target is a claim about the target, and a claim that
  is no longer true is refused whether or not a token came with it.
* **The same settlement vocabulary.** A launch promises a process, so a
  returned ``Popen`` consumes it. A reply promises that an operator's words
  were read, which no ``Popen`` can establish, so it is ``accepted`` and waits
  for a run to say it read them.
* **The same worker.** ``plan_launch.launch_plan`` and ``intervention`` do the
  actual work, unchanged. Nothing here reimplements a launch, a mailbox append,
  or the registered workspace binding a prepared plan is launched against.

The reply text passes through and is never stored: it reaches
``launch_plan``'s stdin or the mailbox, and every journal write goes through
the persist allowlist that has no field to put it in.
"""

from __future__ import annotations

from pathlib import Path

from . import action_rules as portable_actions
from . import (
    intervention,
    operation_store,
    plan_launch,
    plan_pins_models,
)
from . import operation_rules as operations
from .run_actions_models import ActionOutcome, ActionRefused, Guard
from .run_actions_steps import (
    _canonical,
    _carry_out,
    _check_freshness,
    _close_out,
    _inspect,
    _selected_question,
    _settle,
)


def perform(
    plan_dir: str | Path,
    *,
    action: str,
    operation_id: str | None = None,
    state_dir: str | Path | None = None,
    reply_text: str | None = None,
    profile: plan_pins_models.LaunchProfile | None = None,
    action_token: str | None = None,
    question_id: str | None = None,
    run_id: str | None = None,
    require_active_run: bool = False,
    guard: Guard | None = None,
    deliver_by: float | None = None,
    command_id: str | None = None,
) -> ActionOutcome:
    """Admit, check, carry out, and settle one mutation on one plan.

    The order is the whole design and every step of it is load-bearing:

    1. Read the plan. Never the caller's copy of it -- a request is answered
       against what the corpus says now, because that is what the mutation is
       about to act on.
    2. Refuse a stale target, *before* admission, so a refused request leaves
       no row behind and cannot spend an idempotency key.
    3. Admit durably. This is the cross-process gate: a resend of the same key
       is the first attempt's record, and a different key arriving while that
       attempt is outstanding is refused rather than started alongside it.
    4. Run the caller's guard, if it has one, and close the row out when it
       refuses. The guard is what a surface knows and this module does not --
       an in-flight launch table, for instance.
    5. Record dispatch, *then* do the work. An interruption between them is the
       difference between "demonstrably did not run" and "nobody can say", and
       this ordering is the only thing that buys the first answer.
    6. Settle for what actually happened, which for a reply is not the same
       thing as what was started.
    """
    method = portable_actions.method_for_action(action)
    canonical = _canonical(plan_dir)
    facts = _inspect(canonical, action=action, state_dir=state_dir)
    _check_freshness(
        facts,
        action=action,
        action_token=action_token,
        question_id=question_id,
        run_id=run_id,
        require_active_run=require_active_run,
    )
    selected = _selected_question(facts, action, question_id)

    admission = operation_store.admit_operation(
        canonical,
        operation_id=(
            operation_id
            if operation_id is not None
            else operation_store.new_operation_id()
        ),
        method=method,
        state_dir=state_dir,
        # The run the operator acted on, recorded so the row names what it was
        # about. For a resume that is the *paused* run, and the run that reads
        # the reply will be a different one -- which is exactly why a
        # reply-bearing operation is never settled by a run merely being there.
        run_id=facts.run_id,
        question_id=selected,
        # Both are ``None`` for a local surface and set for a delivered one.
        # ``deliver_by`` records the window the action was submitted inside, so
        # a row outliving it is knowable rather than merely old; ``command_id``
        # marks the row as one a delivering client admitted, which is what lets
        # a restart settle it without touching a launch a local caller is
        # running.
        deliver_by=deliver_by,
        command_id=command_id,
    )
    if not admission.admitted:
        if admission.replayed and admission.record is not None:
            return ActionOutcome(
                action=action,
                method=method,
                operation=operations.export_operation(admission.record),
                facts=facts,
                replayed=True,
                question_id=selected,
                admission=admission,
            )
        raise admission.error()

    identifier = admission.operation_id
    if guard is not None:
        refusal = guard(facts)
        if refusal is not None:
            reason, message = refusal
            # Withdrawn while still pending, which is the only window in which
            # withdrawal means anything: nothing was attempted, so the row is
            # closed rather than left holding the plan's scope behind a
            # mutation that will never run.
            _close_out(
                canonical,
                identifier,
                state_dir,
                status=operations.OPERATION_CANCELLED,
                detail_code=operations.DETAIL_LAUNCH_REFUSED,
            )
            raise ActionRefused(reason, message)

    operation_store.mark_dispatched(
        canonical, identifier, state_dir=state_dir, run_id=facts.run_id
    )
    try:
        launch, closure_id = _carry_out(
            canonical,
            action,
            reply_text=reply_text,
            profile=profile,
            state_dir=state_dir,
            question_id=selected,
        )
    except plan_launch.LaunchError as error:
        _close_out(
            canonical,
            identifier,
            state_dir,
            status=portable_actions.launch_closure(
                error.reason, spawned=getattr(error, "spawned", False)
            ),
            detail_code=operations.DETAIL_LAUNCH_REFUSED,
        )
        raise
    except intervention.InterventionError, OSError, ValueError:
        # Attempted and not carried out. The row says ``unconfirmed`` rather
        # than ``rejected`` because a mailbox append that raised may still have
        # landed, and claiming otherwise is the one thing this gate must not
        # do.
        _close_out(
            canonical,
            identifier,
            state_dir,
            status=operations.OPERATION_UNCONFIRMED,
            detail_code=operations.DETAIL_NO_RESULT,
        )
        raise

    return ActionOutcome(
        action=action,
        method=method,
        operation=_settle(canonical, identifier, method, state_dir=state_dir),
        facts=facts,
        launch=launch,
        closure_id=closure_id,
        question_id=selected,
        admission=admission,
    )


def launch_run(
    plan_dir: str | Path,
    *,
    operation_id: str | None = None,
    profile: plan_pins_models.LaunchProfile | None = None,
    state_dir: str | Path | None = None,
    guard: Guard | None = None,
    deliver_by: float | None = None,
    command_id: str | None = None,
) -> ActionOutcome:
    """Start a run for a plan that is not running one."""
    return perform(
        plan_dir,
        action=portable_actions.ACTION_LAUNCH,
        operation_id=operation_id,
        profile=profile,
        state_dir=state_dir,
        guard=guard,
        deliver_by=deliver_by,
        command_id=command_id,
    )


def resume_with_reply(
    plan_dir: str | Path,
    *,
    reply_text: str,
    operation_id: str | None = None,
    profile: plan_pins_models.LaunchProfile | None = None,
    state_dir: str | Path | None = None,
    action_token: str | None = None,
    question_id: str | None = None,
    run_id: str | None = None,
    guard: Guard | None = None,
    deliver_by: float | None = None,
    command_id: str | None = None,
) -> ActionOutcome:
    """Answer a paused plan, spawning the resumed run that reads the reply."""
    return perform(
        plan_dir,
        action=portable_actions.ACTION_RESUME,
        operation_id=operation_id,
        reply_text=reply_text,
        profile=profile,
        state_dir=state_dir,
        action_token=action_token,
        question_id=question_id,
        run_id=run_id,
        guard=guard,
        deliver_by=deliver_by,
        command_id=command_id,
    )


def reply_to_question(
    plan_dir: str | Path,
    *,
    text: str,
    operation_id: str | None = None,
    state_dir: str | Path | None = None,
    action_token: str | None = None,
    question_id: str | None = None,
    run_id: str | None = None,
    deliver_by: float | None = None,
    command_id: str | None = None,
) -> ActionOutcome:
    """Answer the live question of a run that is already there."""
    return perform(
        plan_dir,
        action=portable_actions.ACTION_REPLY,
        operation_id=operation_id,
        reply_text=text,
        state_dir=state_dir,
        action_token=action_token,
        question_id=question_id,
        run_id=run_id,
        require_active_run=True,
        deliver_by=deliver_by,
        command_id=command_id,
    )


# ---------------------------------------------------------------------------
# Internals


__all__ = [
    "ActionOutcome",
    "ActionRefused",
    "launch_run",
    "perform",
    "reply_to_question",
    "resume_with_reply",
]
