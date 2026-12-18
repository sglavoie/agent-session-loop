"""The review verdict gate: adjudicate a review session's verdict after its turn."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import (
    durability,
    events,
    handoff_guards,
    plans_errors,
    plans_models,
    plans_payloads,
    plans_snapshot,
    review_repair,
    review_session_contract,
    review_transitions,
    run_persistence,
    run_termination,
    turn_execution_commit,
)
from .session_verification import _reinspect_after_revert


def _enforce_review_verdict(
    *,
    event_path: Path,
    payload: dict[str, Any],
    persistence: run_persistence._RunPersistence,
    before: plans_models.PlanSnapshot,
    after: plans_models.PlanSnapshot,
    session_id: str,
    session_label: str,
    session_details: dict[str, Any],
    turn_payload: dict[str, Any],
    paths: dict[str, Path],
    plan_cache: plans_snapshot.PlanSnapshotCache,
    append_handoff_note: handoff_guards.HandoffNoteAppender,
    require_artifact: bool = False,
    stop_after_current_pending: bool = False,
) -> tuple[str, plans_models.PlanSnapshot | None]:
    """Validate and persist the final review verdict.

    ``require_artifact=True`` (review sessions at or above
    :data:`STRUCTURED_REVIEW_MIN_VERSION`) additionally requires a valid,
    consistent ``final-review.json``; v1 review sessions stay
    Markdown-compatible.

    Returns ``("pass", None)`` for a valid verdict. An invalid verdict always
    reverts the review session to ``pending`` with the exact validation error
    as a Handoff note, then either returns ``("retry", snapshot)`` — the caller
    adopts the snapshot and ``continue``s, so the main loop re-selects and
    re-runs the same review session — or ``("pause", snapshot)`` once the
    repair is exhausted or ``stop_after_current_pending`` says an operator
    stop must win over another turn (the caller must ``break``).
    """
    review_path = review_session_contract.final_review_output_path(before.plan_dir)
    verdict = handoff_guards._read_review_verdict(
        before.plan_dir, require_artifact=require_artifact
    )
    if verdict.get("ok") and verdict.get("findings"):
        error: str | None
        try:
            plan = review_repair.plan_review_repair_sessions(
                before.plan_dir, review_session_id=session_id
            )
        except plans_errors.PlanError as exc:
            error = str(exc)
        else:
            error = None if plan.ok else plan.error or plan.reason
        if error:
            verdict = {
                **verdict,
                "ok": False,
                "reason": "malformed-review-repair",
                "error": error,
            }
    cursor = review_transitions.REVIEW_VERDICT_MACHINE.start()
    # Fingerprint this rejection and compare against the retries already
    # recorded for this session in the current review cycle (read before the
    # new retry event is appended). An identical rejection cannot loop, and the
    # attempt cap bounds a reviewer that keeps producing *different* malformed
    # artifacts.
    graded = review_transitions.adjudicate_review_verdict(
        verdict=verdict,
        priors=review_transitions.read_prior_review_verdict_retries(
            event_path, session_id
        ),
        stop_after_current_pending=stop_after_current_pending,
    )
    cursor.advance(graded.event)
    if graded.accepted:
        with persistence.lock:
            turn_payload["review_verdict"] = {
                "passed": True,
                **{key: value for key, value in verdict.items() if key != "ok"},
            }
            durability.write_json_file(paths["result"], turn_payload, durable=True)
        return ("pass", None)

    error = verdict.get("error", "invalid review verdict")
    failure_note = f"review verdict validation failed: {error}"
    reverted = handoff_guards._revert_session_status_to_pending(
        after,
        session_id,
        failure_note=failure_note,
        append_handoff_note=append_handoff_note,
    )
    snapshot_after = _reinspect_after_revert(
        before.plan_dir, after, reverted, plan_cache
    )

    repair_payload = graded.to_payload()
    with persistence.lock:
        payload["final_snapshot"] = plans_payloads.snapshot_payload(snapshot_after)
        payload["review_verdict"] = None
        turn_payload["review_verdict"] = {
            "passed": False,
            "reason": "invalid-review-verdict",
            **{
                key: value
                for key, value in verdict.items()
                if key not in ("ok", "reason")
            },
            "failure_reason": verdict.get("reason"),
            **repair_payload,
        }
        durability.write_json_file(paths["result"], turn_payload, durable=True)
    turn_execution_commit.record_turn_rejected(
        event_path=event_path,
        payload=payload,
        persistence=persistence,
        turn_payload=turn_payload,
        session_id=session_id,
        guard="review-verdict",
        reason="invalid-review-verdict",
        revert=reverted,
        detail={"failure_reason": verdict.get("reason"), "attempt": graded.attempt},
    )

    if graded.action == "retry":
        persistence.append_event(
            event_path,
            events.REVIEW_VERDICT_RETRY_EVENT,
            {
                "run_id": payload.get("run_id"),
                **plans_payloads.session_identity_payload(session_id),
                "attempt": graded.attempt,
                "max_attempts": graded.max_attempts,
                "fingerprint": graded.fingerprint,
                "failure_reason": verdict.get("reason"),
                "error": str(error),
            },
        )
        cursor.advance("resubmit")
        return ("retry", snapshot_after)

    details = {
        **session_details,
        "review_output_path": str(review_path),
        "error": str(error),
        "failure_reason": verdict.get("reason"),
        **repair_payload,
    }
    if "review_artifact_path" in verdict:
        details["review_artifact_path"] = verdict["review_artifact_path"]
    run_termination._pause_run(
        event_path,
        payload,
        reason="verify-failed",
        message=(f"review verdict validation failed for {session_label}: {error}"),
        details=details,
        persistence=persistence,
    )
    return ("pause", snapshot_after)
