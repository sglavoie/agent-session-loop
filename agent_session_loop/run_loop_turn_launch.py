"""Loop pass: stage redirects, replies and guidance just before the turn launches."""

from __future__ import annotations

import functools

from . import (
    control_plane_failures,
    events,
    guards,
    harnesses,
    run_selection,
)
from .run_loop_carried_corrections import (
    _launch_carried_corrections,
    _release_carried_corrections,
    _TurnDelivery,
)
from .run_loop_frame import LoopSignal, RunFrame, RunResult


def _stage_turn_launch(frame: RunFrame) -> RunResult | LoopSignal | None:
    """Capture baselines and stage redirects, replies and guidance before launch."""
    if frame.pending_redirect is not None:
        # Consumed at the last point before the turn starts, and only
        # against the session it was accepted for. Selection can move on
        # while a correction is in flight -- a repair child, the
        # generated review -- and a correction spent on a session the
        # operator was not talking about is worse than one dropped, so
        # the mismatch is recorded and the slot cleared either way.
        frame.consumed_redirect = frame.pending_redirect
        frame.pending_redirect = None
        frame.ctx.persistence.append_event(
            frame.ctx.event_path,
            events.REDIRECT_CONTINUATION_EVENT,
            {
                "run_id": frame.ctx.run_id,
                "turn_index": frame.turn_index,
                **frame.session_identity,
                "outcome": (
                    "resumed"
                    if frame.consumed_redirect.session_id == frame.session_id
                    else "dropped"
                ),
                "redirect": frame.consumed_redirect.to_payload(),
                "harness": frame.turn_harness,
                "conversation": frame.continuation.resume_conversation_id,
                "interrupted_operations": list(
                    frame.consumed_redirect.resumable_operation_ids()
                ),
            },
        )
        if frame.consumed_redirect.session_id == frame.session_id:
            with frame.ctx.persistence.lock:
                frame.active_turn["redirect_resumed"] = (
                    frame.consumed_redirect.to_payload()
                )

    if frame.use_reply_prompt:
        assert frame.reply_source_meta is not None and frame.turn_reply is not None
        # Consumption is explicit rather than positional: a mailbox
        # continuation can begin on any later turn index, and no reply
        # may leak into a subsequent session prompt.
        frame.pending_reply = None
        if frame.turn_reply.process_start:
            frame.ctx.reply_state_preserver.mark_consumed()
        frame.reply_event_payload = {
            "run_id": frame.ctx.run_id,
            "turn_index": frame.turn_index,
            "session_id": frame.session_id,
            "reply_length": len(frame.turn_reply.text),
            "source": frame.reply_source_meta,
        }
        if frame.turn_reply.question_id is not None:
            frame.reply_event_payload.update(
                {
                    "origin": frame.turn_reply.origin,
                    "question_id": frame.turn_reply.question_id,
                }
            )
        frame.ctx.persistence.append_event(
            frame.ctx.event_path,
            events.REPLY_PROVIDED_EVENT,
            frame.reply_event_payload,
        )
    elif frame.use_resolution_prompt:
        assert (
            frame.resolution_source_meta is not None
            and frame.turn_resolution is not None
        )
        # Clear the pending object before recording turn start. A
        # successful start therefore consumes this exact resolution
        # once, even when the same session needs another turn later.
        frame.pending_resolution = None
        frame.ctx.persistence.append_event(
            frame.ctx.event_path,
            events.RESOLUTION_CONSUMED_EVENT,
            {
                "run_id": frame.ctx.run_id,
                "turn_index": frame.turn_index,
                "session_id": frame.session_id,
                "question_id": frame.turn_resolution.question_id,
                "resolution_message_id": (frame.turn_resolution.resolution_message_id),
                "resolution_seq": frame.turn_resolution.resolution_seq,
                "action": frame.turn_resolution.action,
                "note_length": frame.resolution_source_meta["note_length"],
                "source": frame.resolution_source_meta,
            },
        )

    # Materialized per turn, not once per run: the guard-bin directory
    # must exist before the child's PATH names it, and a guard added
    # during the previous turn has to be armed for this one. The
    # workspace binding is refreshed here too, because it is what turns
    # the absolute path a tool call carries into the `alias:path` a
    # rule is written in, and a run can change harness mid-flight.
    with frame.run_control_lock:
        frame.ctx.guard_controller.set_workspace_aliases(
            {
                repository.alias: str(repository.root)
                for repository in frame.workspace.repositories
            }
            if frame.workspace is not None
            else guards.legacy_workspace_aliases(frame.cwd)
        )
        frame.ctx.guard_controller.mark_turn_snapshot(frame.protected_path_baseline)
        # The worker may read an externally changed alias it cannot
        # write, but its own edit tools are refused there: the
        # postflight comparison no longer convicts that alias, so this
        # lane is what still tells the worker it is out of scope.
        frame.ctx.guard_controller.set_external_read_only_aliases(
            frame.external_change_aliases
            - frozenset(
                frame.session_scope.writes if frame.session_scope is not None else ()
            )
        )
        frame.turn_env = frame.ctx.guard_controller.prepare_turn(
            harness=frame.turn_harness,
            pretool_armed=harnesses.get_adapter(
                frame.turn_harness
            ).enforces_guard_pretool,
        )
        guards_at_launch = frame.ctx.guard_controller.to_payload()
        if guards_at_launch:
            frame.active_turn["guards"] = guards_at_launch
            frame.ctx.control_payload.update(
                guards=guards_at_launch,
                guard_harness=frame.turn_harness,
                guard_turn_index=frame.turn_index,
            )
            with frame.ctx.persistence.lock:
                frame.ctx.payload["control"] = dict(frame.ctx.control_payload)
    # A worker's own `asl inbox read` that fails is invisible from here unless
    # it says so; this names where it reports (ASI-169).
    frame.turn_env[control_plane_failures.ENV_VAR] = str(
        frame.paths["artifact_dir"] / control_plane_failures.FILE_NAME
    )

    frame.record_guidance_delivery = (
        functools.partial(
            run_selection._record_next_turn_guidance_delivery,
            plan_dir=frame.before.plan_dir,
            state_dir_arg=frame.args.state_dir,
            event_path=frame.ctx.event_path,
            append_event=frame.ctx.persistence.append_event,
            pending_guidance=frame.packet_inputs.pending_guidance,
            harness=frame.turn_harness,
            run_id=frame.ctx.run_id,
            session_id=frame.session_id,
            turn_index=frame.turn_index,
        )
        if (
            frame.packet_inputs.pending_guidance
            and harnesses.delivers_guidance_next_turn(frame.turn_harness)
        )
        else None
    )

    # The launch side of the coalescing boundary, and this attempt's
    # alone: it settles the carry as delivered when the harness reports
    # the prompt submitted, and hands it back below if the turn ended
    # without ever getting that far.
    frame.turn_delivery = _TurnDelivery(
        frame.ctx,
        plan_dir=frame.before.plan_dir,
        state_dir_arg=frame.args.state_dir,
        carried=frame.turn_corrections,
        session_id=frame.session_id,
        turn_index=frame.turn_index,
        harness=frame.turn_harness,
    )

    # The last durable statement made while it is still true that the
    # words have not gone out. After this line the journal can no longer
    # prove this attempt did not submit, which is the entire reason a
    # crash from here on reads as a question instead of an invitation to
    # deliver the same correction again.
    if not _launch_carried_corrections(
        frame.ctx,
        plan_dir=frame.before.plan_dir,
        state_dir_arg=frame.args.state_dir,
        carried=frame.turn_corrections,
        session_id=frame.session_id,
        turn_index=frame.turn_index,
        harness=frame.turn_harness,
    ):
        # Undeclarable, so unsendable. The carry goes back by the same
        # route every other prelaunch refusal uses -- a best effort,
        # since the journal that just refused one line may refuse this
        # one too, and a carry left standing is reported as uncertain
        # rather than handed out again.
        _release_carried_corrections(
            frame.ctx,
            plan_dir=frame.before.plan_dir,
            state_dir_arg=frame.args.state_dir,
            carried=frame.turn_corrections,
            session_id=frame.session_id,
            turn_index=frame.turn_index,
            harness=frame.turn_harness,
        )
        frame.ctx.record_final_snapshot(frame.before)
        frame.ctx.pause(
            reason=events.PAUSE_REASON_REDIRECT_DELIVERY_UNRECORDABLE,
            message=(
                "the redirect journal would not record that this turn's "
                "prompt was about to be submitted, so the turn was not "
                "started"
            ),
            details={
                "session_id": frame.session_id,
                "turn_index": frame.turn_index,
                "harness": frame.turn_harness,
                "operation_ids": list(frame.turn_corrections.operation_ids())
                if frame.turn_corrections is not None
                else [],
            },
        )
        return LoopSignal.BREAK
    return None
