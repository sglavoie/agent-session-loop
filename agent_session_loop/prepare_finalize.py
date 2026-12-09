"""Baseline, correction summary and final preflight stages of ``asl prepare``."""

from __future__ import annotations

from pathlib import Path

from . import contracts, preflight, preflight_cli
from .prepare_baseline import _run_baseline_stage
from .prepare_commands import _format_run_command
from .prepare_corrections import CorrectionOutcome
from .prepare_models import (
    CORRECTION_ALREADY_APPLIED,
    CORRECTION_APPLIED,
    CORRECTION_BLOCKED,
)
from .prepare_rebind import _workspace_rebind_summary
from .prepare_results import (
    PREPARE_EXIT_REASON_BASELINE_UNSATISFIED,
    PREPARE_EXIT_REASON_NOT_LOOP_READY,
    PREPARE_EXIT_REASON_OK,
    PREPARE_STAGE_BASELINE,
    PREPARE_STAGE_CORRECTIONS,
    PREPARE_STAGE_PREFLIGHT,
    PREPARE_STEP_FAILED,
    PREPARE_STEP_OK,
    PrepareBlocker,
    PrepareResult,
    PrepareStep,
)
from .prepare_run import PrepareRun
from .prepare_structure import _refresh_draft_readiness
from .prepare_validation_store import ensure_plan_metadata
from .verification_models import VerificationContext


def finish_prepare(
    run: PrepareRun,
    *,
    corrections: tuple[CorrectionOutcome, ...],
    canonical_cwd: Path,
    state_dir: str | Path | None,
    harness: str,
    harness_model: str | None,
    spark: bool,
    review_harness: str | None,
    review_harness_model: str | None,
) -> PrepareResult:
    """Run the baseline and loop-ready preflight stages after validation."""
    ensure_plan_metadata(run.plan_dir, canonical_cwd)
    verification_context = VerificationContext.from_plan(run.plan_dir, canonical_cwd)
    run.workspace_summary = (
        _workspace_rebind_summary(
            verification_context.root,
            verification_context.workspace.registry,
            resolved=verification_context.workspace,
        )
        if verification_context.workspace is not None
        else None
    )

    applied = sum(1 for o in corrections if o.status == CORRECTION_APPLIED)
    already = sum(1 for o in corrections if o.status == CORRECTION_ALREADY_APPLIED)
    blocked = sum(1 for o in corrections if o.status == CORRECTION_BLOCKED)
    run.steps.append(
        PrepareStep(
            PREPARE_STAGE_CORRECTIONS,
            PREPARE_STEP_OK,
            f"{applied} applied, {already} already applied, {blocked} blocked",
        )
    )
    _refresh_draft_readiness(run.plan_dir)

    contracts_by_session = {
        sid: contracts.read_completion_contract(run.plan_dir, sid)
        for sid in run.session_ids
    }
    baseline_summary = _run_baseline_stage(
        run.plan_dir, verification_context, contracts_by_session
    )
    if baseline_summary["unsatisfied"]:
        for entry in baseline_summary["unsatisfied"]:
            run.blockers.append(
                PrepareBlocker(
                    stage=PREPARE_STAGE_BASELINE,
                    session_id=entry["session_id"],
                    message=(
                        f"check {entry['name']!r} expected "
                        f"{entry['expectation']!r}, got {entry['status']!r}: "
                        f"{entry['detail']}"
                    ),
                )
            )
        run.steps.append(
            PrepareStep(
                PREPARE_STAGE_BASELINE,
                PREPARE_STEP_FAILED,
                (
                    f"{len(baseline_summary['unsatisfied'])} of "
                    f"{baseline_summary['check_count']} baseline check(s) "
                    "unsatisfied"
                ),
            )
        )
        return run.failed(
            PREPARE_EXIT_REASON_BASELINE_UNSATISFIED,
            corrections=corrections,
            baseline_summary=baseline_summary,
        )
    if baseline_summary["check_count"] == 0:
        baseline_detail = "no checks declare a baseline expectation"
    else:
        baseline_detail = (
            f"{baseline_summary['check_count']} baseline check(s) satisfied"
        )
        if baseline_summary["reused"]:
            baseline_detail += " (cached evidence reused)"
    run.steps.append(
        PrepareStep(PREPARE_STAGE_BASELINE, PREPARE_STEP_OK, baseline_detail)
    )

    report = preflight.run_preflight(
        run.plan_dir, cwd=canonical_cwd, state_dir=state_dir
    )
    mark_blockers = preflight_cli._mark_loop_ready_blockers(report)
    if mark_blockers:
        for finding in mark_blockers:
            run.blockers.append(
                PrepareBlocker(
                    stage=PREPARE_STAGE_PREFLIGHT,
                    category=finding.category,
                    session_id=finding.session_id or None,
                    message=finding.message,
                )
            )
        run.steps.append(
            PrepareStep(
                PREPARE_STAGE_PREFLIGHT,
                PREPARE_STEP_FAILED,
                preflight_cli._mark_loop_ready_refusal_message(mark_blockers),
            )
        )
        return run.failed(
            PREPARE_EXIT_REASON_NOT_LOOP_READY,
            corrections=corrections,
            baseline_summary=baseline_summary,
        )
    marked, mark_error = preflight_cli._mark_loop_ready(report)
    if not marked:
        run.blockers.append(
            PrepareBlocker(
                stage=PREPARE_STAGE_PREFLIGHT,
                message=mark_error or "could not mark the plan loop-ready",
            )
        )
        run.steps.append(
            PrepareStep(
                PREPARE_STAGE_PREFLIGHT,
                PREPARE_STEP_FAILED,
                mark_error or "could not mark the plan loop-ready",
            )
        )
        return run.failed(
            PREPARE_EXIT_REASON_NOT_LOOP_READY,
            corrections=corrections,
            baseline_summary=baseline_summary,
        )
    run.steps.append(
        PrepareStep(PREPARE_STAGE_PREFLIGHT, PREPARE_STEP_OK, "plan marked loop-ready")
    )

    return PrepareResult(
        ok=True,
        reason=PREPARE_EXIT_REASON_OK,
        plan_dir=run.plan_dir,
        source_path=run.source_path,
        session_ids=run.session_ids,
        steps=tuple(run.steps),
        blockers=tuple(run.blockers),
        corrections=corrections,
        baseline=baseline_summary,
        marked_loop_ready=True,
        run_command=_format_run_command(
            run.plan_dir,
            cwd=canonical_cwd,
            harness_name=harness,
            harness_model=harness_model,
            spark=spark,
            review_harness=review_harness,
            review_harness_model=review_harness_model,
        ),
        resume_command=run.resume_command,
        workspace=run.workspace_summary,
    )
