"""Accept all-clear reviews with outstanding replay checks and retry their gates."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import (
    contracts,
    durability,
    events,
    handoff_guard_snapshots,
    live_verification,
    plans_content_hash,
    plans_errors,
    plans_models,
    repository_evidence,
    review,
    review_delta,
    review_verification_history,
    run_persistence,
    verification_models,
    verification_run,
    verification_transitions,
)
from .run_completion_types import RunContext


def capture_inputs(
    plan_dir: Path, context: verification_models.VerificationContext
) -> dict[str, Any] | None:
    """Bind the reviewed plan and verdict to its verification roots."""
    output, artifact = review_delta._review_artifact_digests(plan_dir)
    if not output or not artifact:
        return None
    try:
        plan = plans_content_hash.stable_readiness_sha256(plan_dir)
    except OSError, UnicodeError, plans_errors.PlanError:
        return None
    return {
        "plan_sha256": plan,
        "review_output_sha256": output,
        "review_artifact_sha256": artifact,
        "cwd": str(context.root),
        "registry_digest": context.registry_digest,
    }


def _failed_checks(
    failures: Sequence[verification_models.CheckResult],
) -> list[dict[str, Any]]:
    return [
        {
            "name": check.name,
            "kind": check.kind,
            "repo": check.repo,
            "failure_reason": check.failure_reason,
            "returncode": check.returncode,
            "stderr_artifact_path": check.stderr_artifact_path,
        }
        for check in failures
    ]


def accept_outstanding_checks(
    *,
    contract: contracts.CompletionContract,
    result: verification_models.VerificationResult,
    verdict: Mapping[str, Any],
    inputs: dict[str, Any] | None,
    current_inputs: dict[str, Any] | None,
    reviewed_workspace_sha256: Any,
    run_id: str,
    turn_index: int,
) -> tuple[dict[str, Any], verification_transitions.BroadFailureDeferral] | None:
    """Accept the review when every failed gate belongs to broad replay."""
    failures = verification_transitions.broad_failures_only(result)
    if (
        not failures
        or inputs is None
        or inputs != current_inputs
        or verdict.get("ok") is not True
        or verdict.get("outcome") != review.REVIEW_OUTCOME_ALL_CLEAR
        or verdict.get("total_findings") != 0
    ):
        return None
    gates = [check for check in contract.verify.checks if not check.on_failure_of]
    authenticated = {
        check.name
        for check in gates
        if isinstance(check, contracts.CommandCheck) and check.generated_gate
    }
    passed = {check.name for check in result.checks if check.status == "pass"}
    if len(authenticated) != 2 or not authenticated.issubset(passed):
        return None
    if not {check.name for check in gates}.issubset(
        {check.name for check in result.checks}
    ):
        return None
    identity = f"{run_id}:{turn_index}"
    checks = _failed_checks(failures)
    record = {
        "id": identity,
        "status": "pending",
        "source_run_id": run_id,
        "source_turn_index": turn_index,
        "session_id": result.session_id.value,
        "inputs": {**inputs, "workspace_sha256": reviewed_workspace_sha256},
        "checks": checks,
    }
    acceptance = verification_transitions.BroadFailureDeferral(
        acceptance={
            "accepted": True,
            "reason": review_verification_history.ACCEPTANCE_REASON,
            "review_verification_id": identity,
            "review_outcome": review.REVIEW_OUTCOME_ALL_CLEAR,
            "deferred_failure_names": [check.name for check in failures],
            "deferred_failure_count": len(failures),
        },
        deferred_failures=checks,
    )
    return record, acceptance


def _retry_inputs(
    plan_dir: Path,
    context: verification_models.VerificationContext,
    *,
    exclude: tuple[str, ...],
    include_ignored: bool,
) -> dict[str, Any] | None:
    inputs = capture_inputs(plan_dir, context)
    if inputs is None:
        return None
    if context.workspace is None:
        snapshots = handoff_guard_snapshots._capture_legacy_implementation_snapshot(
            cwd=context.root,
            plan_dir=plan_dir,
            exclude=exclude,
            include_ignored=include_ignored,
        )
    else:
        workspace = context.workspace
        snapshots = handoff_guard_snapshots._capture_workspace_write_guard_snapshot(
            workspace=workspace,
            plan_dir=plan_dir,
            exclude=exclude,
            include_ignored=include_ignored,
        )
        if any(
            item.repository.path not in snapshots for item in workspace.repositories
        ):
            return None
    digest = review_verification_history.workspace_digest(snapshots)
    return None if digest is None else {**inputs, "workspace_sha256": digest}


def _remaining_contract(
    contract: contracts.CompletionContract, names: Sequence[str]
) -> contracts.CompletionContract | None:
    """Keep the remaining gates and any diagnostics they can still trigger."""
    selected = set(names)
    checks: list[contracts.VerificationCheck] = []
    for check in contract.verify.checks:
        dependencies = tuple(name for name in check.on_failure_of if name in selected)
        if check.name in selected and not check.on_failure_of:
            checks.append(check)
        elif dependencies:
            checks.append(replace(check, on_failure_of=dependencies))
    if {check.name for check in checks if not check.on_failure_of} != selected:
        return None
    return replace(contract, verify=replace(contract.verify, checks=tuple(checks)))


def retry_outstanding_checks(
    ctx: RunContext,
    snapshot: plans_models.PlanSnapshot,
    pending: dict[str, Any],
    *,
    exclude: tuple[str, ...],
    include_ignored: bool,
) -> str:
    """Replay just the checks still owed and publish one durable settlement."""
    session_id = pending["session_id"]
    names = [check["name"] for check in pending["checks"]]
    detail = {
        "id": pending["id"],
        "session_id": session_id,
        "retry_run_id": ctx.run_id,
        "requested_checks": names,
    }
    live: live_verification._LiveVerification | None = None
    result: verification_models.VerificationResult | None = None
    retry_contract: contracts.CompletionContract | None = None

    def current_inputs() -> dict[str, Any] | None:
        return _retry_inputs(
            snapshot.plan_dir,
            ctx.verification_context,
            exclude=exclude,
            include_ignored=include_ignored,
        )

    error = None
    status = "stale"
    try:
        contract_sha256 = pending.get("contract_sha256")
        if (
            pending["review_accepted"]
            and isinstance(contract_sha256, str)
            and pending.get("review_guard_exclude") == list(exclude)
            and pending.get("review_guard_include_ignored") == include_ignored
            and current_inputs() == pending.get("inputs")
        ):
            contract = contracts.read_completion_contract(
                snapshot.plan_dir, session_id, expected_sha256=contract_sha256
            )
            if contract is not None:
                retry_contract = _remaining_contract(contract, names)
        if retry_contract is not None:
            checks = retry_contract.verify.checks
            live = live_verification._LiveVerification(
                event_path=ctx.event_path,
                payload=ctx.payload,
                progress=ctx.progress,
                persistence=ctx.persistence,
                run_id=ctx.run_id,
                turn_index=None,
                session_id=session_id,
                session_label=f"review session {session_id}",
                total_sessions=len(snapshot.sessions),
                check_count=len(checks),
                check_names=tuple(check.name for check in checks),
                check_kinds=tuple(check.kind for check in checks),
                check_repos=tuple(check.repo for check in checks),
                parallel=retry_contract.verify.parallel,
                review_verification_id=pending["id"],
            )
            live.start()
            result = verification_run.run_verification(
                retry_contract,
                context=ctx.verification_context,
                observer=live.observer(),
                artifact_dir=ctx.run_dir / "review-verification" / "verification",
            )
            if not set(names).issubset(check.name for check in result.checks):
                status = "unavailable"
                error = "verification retry returned incomplete check results"
            elif current_inputs() == pending.get("inputs"):
                status = "passed" if result.passed else "failed"
    except KeyboardInterrupt:
        status = "interrupted"
    except (
        OSError,
        plans_errors.PlanError,
        repository_evidence.RepositoryEvidenceError,
    ) as exc:
        status = "unavailable"
        error = str(exc)

    if result is not None and retry_contract is not None:
        report = verification_transitions.verification_failure_details(
            result, retry_contract
        )
        result_path = ctx.run_dir / "review-verification" / "result.json"
        durability.write_json_file(result_path, report, durable=True)
        detail["retry_result_path"] = str(result_path)
        detail["checks"] = _failed_checks(result.failures)
        for check in result.checks:
            run_persistence._append_process_sweep_event(
                event_path=ctx.event_path,
                persistence=ctx.persistence,
                report=check.sweep,
                phase="verification",
                identity={
                    "run_id": ctx.run_id,
                    "session_id": session_id,
                    "check": check.name,
                },
            )
    detail["status"] = status
    if error is not None:
        detail["error"] = error
    if live is not None and retry_contract is not None:
        live.finish(
            passed=status == "passed",
            passed_count=0
            if result is None
            else sum(check.status == "pass" for check in result.checks),
            executed_count=0 if result is None else len(result.checks),
            skipped_count=0 if result is None else len(result.skipped_checks),
            gate_count=len(names),
            diagnostic_count=len(retry_contract.verify.checks) - len(names),
            reason=status,
            error=error,
        )
    with ctx.persistence.lock:
        ctx.persistence.append_event(
            ctx.event_path, events.REVIEW_VERIFICATION_EVENT, detail
        )
        ctx.payload["review_verification"] = {
            **pending,
            **detail,
            "checks": detail.get("checks", pending["checks"])
            if status in ("passed", "failed")
            else pending["checks"],
        }
        ctx.persistence.write_state(ctx.payload)
    return status
