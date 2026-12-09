"""Admission, freshness and settlement steps behind ``run_actions.perform``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import action_rules as portable_actions
from . import (
    intervention,
    operation_store,
    plan_launch,
    plan_pins_models,
    plans_files,
)
from . import operation_rules as operations
from .run_actions_models import _ASL_ACTION


def _canonical(plan_dir: str | Path) -> Path:
    try:
        return plans_files.canonicalize_path(plan_dir)
    except (OSError, ValueError) as error:
        raise plan_launch.LaunchError(
            plan_launch.LAUNCH_REASON_INVALID_PLAN, f"invalid plan_dir: {error}"
        ) from error


def _inspect(
    plan_dir: Path, *, action: str, state_dir: str | Path | None
) -> intervention.RunFacts:
    """Read the plan's current facts, tolerating a plan a launch will refuse.

    Every action but a launch is *about* something the facts name -- a run, a
    question -- so an unreadable plan is that action's refusal and is raised.
    A launch names nothing yet, and the authority on whether a directory can be
    launched is ``plan_launch.launch_plan``, which says so in launch vocabulary.
    Refusing here first would replace that answer with a vaguer one.
    """
    try:
        return intervention.inspect_run(plan_dir, state_dir=state_dir)
    except intervention.InterventionError:
        if action != portable_actions.ACTION_LAUNCH:
            raise
        return intervention.build_run_facts(
            plan_dir, runner_state={}, lock_active=False, unanswered_ids=()
        )


def _check_freshness(
    facts: intervention.RunFacts,
    *,
    action: str,
    action_token: str | None,
    question_id: str | None,
    run_id: str | None,
    require_active_run: bool,
) -> None:
    """Refuse a request whose target has moved, token or no token.

    A caller that read a snapshot proves it with an action token, and gets
    ASL's full validation: the token fingerprints everything an operator could
    have acted on, so a mismatch means the whole picture is stale. A caller
    that offers none -- a script, say -- has no picture
    to be stale, and forcing it to acquire one would be a new requirement on a
    surface that never had it. What it *named* is still checked: a run id or a
    question id that is no longer current is a stale target, and acting on one
    would answer something other than what was asked.
    """
    asl_action = _ASL_ACTION.get(action)
    if asl_action is None:
        return
    if require_active_run and not facts.run_active:
        raise intervention.InterventionError(
            intervention.REASON_NO_ACTIVE_RUN, intervention.DISABLED_NO_ACTIVE_RUN
        )
    if action_token is not None:
        intervention.validate_action(
            facts,
            asl_action,
            token=action_token,
            question_id=question_id,
            run_id=run_id,
        )
        return
    if run_id is not None and run_id != facts.run_id:
        raise intervention.InterventionError(
            intervention.REASON_RUN_MISMATCH,
            "request names a run that is no longer current",
            details={"current_run_id": facts.run_id},
        )
    if (
        question_id is not None
        and intervention.selected_question_id(facts, question_id) != question_id
    ):
        raise intervention.InterventionError(
            intervention.REASON_QUESTION_MISMATCH,
            "request names a question that is not open on this plan",
            details={"current_question_id": facts.question_id},
        )


def _selected_question(
    facts: intervention.RunFacts, action: str, question_id: str | None
) -> str | None:
    """The question id this action acts on, read from the validated facts."""
    if action == portable_actions.ACTION_LAUNCH:
        return None
    return intervention.selected_question_id(facts, question_id)


def _carry_out(
    plan_dir: Path,
    action: str,
    *,
    reply_text: str | None,
    profile: plan_pins_models.LaunchProfile | None,
    state_dir: str | Path | None,
    question_id: str | None,
) -> tuple[plan_launch.LaunchResult | None, str | None]:
    """Do the work ASL already knows how to do, and nothing besides."""
    if action == portable_actions.ACTION_LAUNCH:
        return (
            plan_launch.launch_plan(plan_dir, profile=profile, state_dir=state_dir),
            None,
        )
    if action == portable_actions.ACTION_RESUME:
        return (
            plan_launch.resume_plan_with_reply(
                plan_dir,
                reply_text=reply_text if reply_text is not None else "",
                profile=profile,
                state_dir=state_dir,
            ),
            None,
        )
    if question_id is None:
        raise intervention.InterventionError(
            intervention.REASON_NO_OPEN_QUESTION,
            "no open question is waiting for a reply",
        )
    outcome = intervention.append_question_reply(
        plan_dir,
        question_id,
        reply_text if reply_text is not None else "",
        state_dir=state_dir,
    )
    return None, outcome.closure_id


def _settle(
    plan_dir: Path,
    operation_id: str,
    method: str,
    *,
    state_dir: str | Path | None,
) -> dict[str, Any]:
    """Record what the attempt established, which depends on what it promised.

    A launch promised a process and a process is what it produced, so the
    operation is finished. A reply promised that an operator's words would be
    read, and starting a process is not that: the row stays ``accepted`` until
    a run appends its own record of having read them. Settling it here would
    credit the reply with something no run has said it did.
    """
    if method in operations.REPLY_BEARING_METHODS:
        return operations.export_operation(
            operation_store.settle_operation(
                plan_dir,
                operation_id,
                operations.OPERATION_ACCEPTED,
                state_dir=state_dir,
            )
        )
    return operations.export_operation(
        operation_store.confirm_operation(plan_dir, operation_id, state_dir=state_dir)
    )


def _close_out(
    plan_dir: Path,
    operation_id: str,
    state_dir: str | Path | None,
    *,
    status: str = operations.OPERATION_REJECTED,
    detail_code: str | None = None,
) -> None:
    """Close a row whose mutation did not happen, best effort.

    Best effort on purpose: the caller is already on its way to answering with
    the refusal that matters, and a journal that cannot be written is not a
    reason to turn a clean refusal into a server error. What it must not do is
    leave the row open, because an open row holds the plan's scope.
    """
    try:
        operation_store.settle_operation(
            plan_dir,
            operation_id,
            status,
            detail_code=detail_code,
            state_dir=state_dir,
        )
    except operations.OperationError, OSError:
        return
