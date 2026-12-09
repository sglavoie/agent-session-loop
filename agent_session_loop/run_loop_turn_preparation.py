"""Loop pass: build the turn prompt and stage the launch."""

from __future__ import annotations

import functools
from pathlib import Path

from . import (
    guidance_delivery,
    harnesses,
    mailbox_plan_guard,
    plans_content_hash,
    redirect_continuation,
    redirect_store_models,
    ref_observations,
    run_commit,
    state,
    turn_baselines,
    turn_execution_artifacts,
    turn_execution_constants,
    turn_execution_executor,
    turn_preflight,
    turn_preparation,
)
from .run_loop_carried_corrections import (
    _carried_corrections,
    _release_carried_corrections,
)
from .run_loop_frame import LoopSignal, RunFrame, RunResult
from .run_loop_turn_launch import _stage_turn_launch as _stage_turn_launch


def _prepare_turn_prompt(frame: RunFrame) -> RunResult | LoopSignal | None:
    """Build the prompt, continuation and active-turn record for the turn."""
    frame.turn_reply = frame.pending_reply
    frame.turn_resolution = frame.pending_resolution
    frame.use_reply_prompt = frame.turn_reply is not None
    frame.use_resolution_prompt = frame.turn_resolution is not None
    # Immediately before the prompt is built, because the boundary the
    # operator experiences is "did it make it into the prompt".
    frame.turn_corrections = _carried_corrections(
        frame.ctx,
        plan_dir=frame.before.plan_dir,
        state_dir_arg=frame.args.state_dir,
        pending=frame.pending_redirect,
        session_id=frame.session_id,
        turn_index=frame.turn_index,
        harness=frame.turn_harness,
        recovery=frame.ctx.redirect_recovery_report,
    )
    turn_prompt = turn_preparation.prepare_turn_prompt(
        frame.ctx,
        snapshot=frame.before,
        classification=frame.classification,
        inputs=frame.packet_inputs,
        args=frame.args,
        cwd=frame.cwd,
        harness=frame.turn_harness,
        session_id=frame.session_id,
        session_label=frame.session_label,
        session_details=frame.session_details,
        session_scope=frame.session_scope,
        workspace=frame.workspace,
        mailbox_enabled=frame.mailbox_enabled,
        reply=frame.turn_reply,
        resolution=frame.turn_resolution,
        corrections=frame.turn_corrections,
    )
    if turn_prompt.paused:
        _release_carried_corrections(
            frame.ctx,
            plan_dir=frame.before.plan_dir,
            state_dir_arg=frame.args.state_dir,
            carried=frame.turn_corrections,
            session_id=frame.session_id,
            turn_index=frame.turn_index,
            harness=frame.turn_harness,
        )
        return LoopSignal.BREAK
    frame.continuation = turn_preparation.prepare_turn_continuation(
        frame.ctx,
        snapshot=frame.before,
        args=frame.args,
        cwd=frame.cwd,
        harness=frame.turn_harness,
        session_id=frame.session_id,
        session_details=frame.session_details,
        session_scope=frame.session_scope,
        workspace=frame.workspace,
        authorization=frame.fresh_conversation,
        # The conversation the correction was written against is the
        # one this attempt continues, and the resumed worker is told
        # which operations were cut short by identifier. The words stay
        # in the redirect journal: this is the handle, not the feedback.
        interrupted_operations=(
            frame.pending_redirect.resumable_operation_ids()
            if frame.pending_redirect is not None
            and frame.pending_redirect.session_id == frame.session_id
            else ()
        ),
    )
    if frame.continuation.paused:
        _release_carried_corrections(
            frame.ctx,
            plan_dir=frame.before.plan_dir,
            state_dir_arg=frame.args.state_dir,
            carried=frame.turn_corrections,
            session_id=frame.session_id,
            turn_index=frame.turn_index,
            harness=frame.turn_harness,
        )
        return LoopSignal.BREAK
    frame.conversation_capture = frame.continuation.capture(
        state.plan_state_dir(frame.before.plan_dir, frame.args.state_dir)
    )
    frame.prompt = turn_prompt.prompt
    frame.reply_source_meta = turn_prompt.reply_source
    frame.resolution_source_meta = turn_prompt.resolution_source
    turn_record = turn_preflight.build_active_turn(
        frame.ctx,
        snapshot=frame.before,
        classification=frame.classification,
        prompt=turn_prompt,
        session_identity=frame.session_identity,
        turn_index=frame.turn_index,
        paths=frame.paths,
        harness=frame.turn_harness,
        model_effort=frame.turn_model_effort,
        spark_route=frame.spark_route,
        cwd=frame.cwd,
    )
    frame.active_turn = turn_record.payload
    if frame.mailbox_enabled:
        frame.active_turn[mailbox_plan_guard.BASELINE_FIELD] = str(
            frame.paths["artifact_dir"] / mailbox_plan_guard.BASELINE_NAME
        )
    frame.total_sessions = turn_record.total_sessions
    log_stream_callback = turn_execution_artifacts.prepare_stream_logs(frame.paths)
    frame.mailbox_poll.set_context(frame.active_turn)
    # Handed to the turn before it starts even though nothing has
    # requested an abort yet: the wait loop can only be cancellable if
    # the signal object already exists when the harness is launched.
    frame.abort_signal = harnesses.AbortSignal()
    frame.mailbox_poll.set_abort(frame.abort_signal)
    # The turn's redirect gate, bound to the same identity a producer
    # reads out of `active_turn` when it submits a correction, and
    # sharing the abort signal above rather than owning a second one:
    # the cooperative cancellation a redirect initiates and the one an
    # operator abort initiates are the same request to the same turn,
    # and the signal is also the only proof the escalation has that the
    # worker was reaped. It watches its own event, not the control
    # wakeup, so a correction never queues behind the control poll.
    frame.turn_redirect = redirect_continuation.TurnRedirect(
        plan_dir=frame.before.plan_dir,
        target=redirect_store_models.RedirectTarget(
            run_id=frame.ctx.run_id,
            session_id=frame.session_id,
            turn_index=frame.turn_index,
            harness=frame.turn_harness,
        ),
        state_dir=frame.args.state_dir,
        wakeup=frame.redirect_wakeup,
        cancellation=frame.abort_signal,
    )
    # The other turn-scoped control input beside the abort signal, and
    # bound to the same identity the delivery ledger records. It stays
    # inert until the harness opens it around the live process.
    frame.delivery_endpoint = guidance_delivery.LiveDeliveryEndpoint(
        guidance_delivery.TurnIdentity(
            run_id=frame.ctx.run_id,
            session_id=frame.session_id,
            turn_index=frame.turn_index,
            harness=frame.turn_harness,
        )
    )
    frame.mailbox_poll.set_live_delivery(frame.delivery_endpoint)

    frame.live_turn = run_commit._LiveTurn(
        payload=frame.ctx.payload,
        event_path=frame.ctx.event_path,
        progress=frame.ctx.progress,
        active_turn=frame.active_turn,
        persistence=frame.ctx.persistence,
        input_wait_probe=functools.partial(
            turn_execution_executor.worker_input_wait_probe,
            plan_dir=frame.before.plan_dir,
            run_id=frame.ctx.run_id,
            session_id=frame.session_id,
            turn_index=frame.turn_index,
            state_dir=frame.args.state_dir,
        ),
        poll_callback=functools.partial(_poll_turn_controls, frame),
        poll_interval=turn_execution_constants.LIVE_CONTROL_POLL_INTERVAL_SECONDS,
        wakeup=frame.wakeup,
    )
    # One executor per turn: the identity and the artifact paths are
    # what make this turn this turn, so they are bound once here
    # rather than repeated at each of the three transitions below.
    frame.turn_executor = turn_execution_executor.TurnExecutor(
        identity=turn_execution_executor.TurnIdentity(
            run_id=frame.ctx.run_id,
            turn_index=frame.turn_index,
            session_id=frame.session_id,
        ),
        paths=frame.paths,
        event_path=frame.ctx.event_path,
        persistence=frame.ctx.persistence,
        progress=frame.ctx.progress,
        plan_cache=frame.ctx.plan_cache,
    )

    frame.stream_callback = turn_execution_artifacts.live_stream_callback(
        log_stream_callback, frame.live_turn
    )

    with frame.run_control_lock:
        frame.ctx.run_control_context = dict(frame.active_turn)
    baselines = turn_baselines.capture_turn_baselines(
        frame.ctx,
        snapshot=frame.before,
        state_dir_arg=frame.args.state_dir,
        cwd=frame.cwd,
        classification=frame.classification,
        workspace=frame.workspace,
        session_scope=frame.session_scope,
        review_base=frame.prepared_review_workspace_snapshot,
        retained_scope_repair=frame.retained_scope_repair,
        regenerated_write_scope=frame.regenerated_write_scope,
        session_id=frame.session_id,
        session_label=frame.session_label,
        session_details=frame.session_details,
        review_guard_excludes=frame.review_guard_excludes,
        review_guard_include_ignored=frame.review_guard_include_ignored,
        active_turn=frame.active_turn,
        live_turn=frame.live_turn,
        paths=frame.paths,
        authorized_external_roots=tuple(
            Path(value)
            for value in frame.ctx.payload["run_config"].get("external_write_root", ())
        ),
    )
    if baselines.paused:
        _release_carried_corrections(
            frame.ctx,
            plan_dir=frame.before.plan_dir,
            state_dir_arg=frame.args.state_dir,
            carried=frame.turn_corrections,
            session_id=frame.session_id,
            turn_index=frame.turn_index,
            harness=frame.turn_harness,
        )
        return LoopSignal.BREAK
    frame.workspace_snapshot_before = baselines.workspace_snapshot
    frame.legacy_snapshot_before = baselines.legacy_snapshot
    frame.review_fingerprint_before = baselines.review_fingerprint
    ref_snapshot = dict(baselines.workspace_snapshot or baselines.legacy_snapshot or {})
    if not ref_snapshot and baselines.review_fingerprint is not None:
        ref_snapshot = {".": baselines.review_fingerprint}
    if ref_snapshot:
        ref_observations.record_boundary(
            ref_snapshot,
            payload=frame.ctx.payload,
            persistence=frame.ctx.persistence,
            event_path=frame.ctx.event_path,
            phase="turn-start",
            session_id=frame.session_id,
            turn_index=frame.turn_index,
        )
    frame.external_digests_before = baselines.external_digests
    frame.turn_started_ns = baselines.turn_started_ns
    frame.pending_exception_guard = baselines.pending_exception_guard
    frame.protected_path_baseline = baselines.protected_path_baseline
    frame.plan_artifacts_before = plans_content_hash.session_artifact_digests(
        frame.before.plan_dir, selected_session_id=frame.session_id
    )
    return None


def _poll_turn_controls(frame: RunFrame) -> None:
    if frame.mailbox_enabled and not frame.abort_signal.armed:
        refusal_path = frame.paths["artifact_dir"] / mailbox_plan_guard.REFUSAL_NAME
        if mailbox_plan_guard.read_worker_refusal(refusal_path) is not None:
            frame.abort_signal.arm(mailbox_plan_guard.REASON)
            return
    frame.mailbox_poll()
