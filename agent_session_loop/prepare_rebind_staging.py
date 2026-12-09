"""Rebasing staged rebind evidence and diagnostics onto the durable plan."""

from __future__ import annotations

from pathlib import Path

from .baseline_cache import BaselineCache, BaselineRecord
from .baseline_evidence import capture_baseline_repository_evidence
from .prepare_results import (
    PrepareBlocker,
    PrepareResult,
    PrepareStep,
)
from .verification_models import VerificationContext


def _rebase_staged_rebind_text(
    value: str,
    *,
    staged_plan_dir: Path,
    plan_dir: Path,
) -> str:
    """Replace an ephemeral staged-plan prefix with the durable plan path."""
    return value.replace(str(staged_plan_dir), str(plan_dir))


def _rebase_staged_baseline_evidence(
    baseline_path: Path,
    *,
    context: VerificationContext,
    staged_plan_dir: Path,
    plan_dir: Path,
) -> None:
    """Re-key staged baseline evidence from the staged copy to the durable plan.

    The staged prepare fingerprints the registered repositories leaving out
    only the staged copy, so a durable plan directory inside one of them is
    captured as untracked content and the published evidence would be stale
    at once. The two captures differ only in that directory, so evidence that
    is still current for the staged copy is current for the durable plan;
    evidence the repositories have since moved past is left stale.
    """
    staged_digest, staged_available = capture_baseline_repository_evidence(
        context, staged_plan_dir
    )
    durable_digest, durable_available = capture_baseline_repository_evidence(
        context, plan_dir
    )
    if staged_digest == durable_digest or not (staged_available and durable_available):
        return
    cache = BaselineCache.load(baseline_path)
    rebased = False
    for key, record in cache.entries().items():
        if record.result.get("aggregate_repository_fingerprint") != staged_digest:
            continue
        result = dict(record.result)
        result["aggregate_repository_fingerprint"] = durable_digest
        if result.get("repository_fingerprint") == staged_digest:
            result["repository_fingerprint"] = durable_digest
        cache.put(key, BaselineRecord(key=key, recipe=record.recipe, result=result))
        rebased = True
    if rebased:
        cache.save()


def _rebase_staged_rebind_diagnostics(
    staged_result: PrepareResult,
    *,
    staged_plan_dir: Path,
    plan_dir: Path,
) -> tuple[tuple[PrepareStep, ...], tuple[PrepareBlocker, ...]]:
    """Replace ephemeral staged-plan paths in operator-facing diagnostics."""

    def rewrite(value: str) -> str:
        return _rebase_staged_rebind_text(
            value,
            staged_plan_dir=staged_plan_dir,
            plan_dir=plan_dir,
        )

    steps = tuple(
        PrepareStep(step.name, step.status, rewrite(step.detail))
        for step in staged_result.steps
    )
    blockers = tuple(
        PrepareBlocker(
            stage=blocker.stage,
            message=rewrite(blocker.message),
            session_id=blocker.session_id,
            category=blocker.category,
        )
        for blocker in staged_result.blockers
    )
    return steps, blockers
