"""Workspace rebind summaries, payloads and failure results for ``asl prepare``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import workspaces
from .plans_files import canonicalize_path
from .prepare_corrections import CorrectionOutcome
from .prepare_results import (
    PREPARE_EXIT_REASON_WORKSPACE_REBIND_FAILED,
    PREPARE_STAGE_AUTHORING,
    PREPARE_STAGE_STRUCTURE,
    PREPARE_STEP_FAILED,
    PREPARE_STEP_SKIPPED,
    PrepareBlocker,
    PrepareResult,
    PrepareStep,
)


def _workspace_rebind_summary(
    workspace_root: str | Path,
    registry: workspaces.RepositoryRegistry,
    *,
    resolved: workspaces.ResolvedWorkspace | None = None,
) -> dict[str, Any]:
    """Return a credential-free workspace binding projection for prepare JSON."""
    canonical_root = canonicalize_path(workspace_root)
    resolved_by_alias = (
        {repository.alias: repository for repository in resolved.repositories}
        if resolved is not None
        else {}
    )
    repositories: list[dict[str, str]] = []
    for repository in registry:
        resolved_repository = resolved_by_alias.get(repository.alias)
        root = (
            resolved_repository.root
            if resolved_repository is not None
            else canonicalize_path(canonical_root / repository.path)
        )
        repositories.append(
            {
                "alias": repository.alias,
                "path": repository.path,
                "origin": repository.origin,
                "root": str(root),
            }
        )
    return {
        "workspace_root": str(canonical_root),
        "registry_digest": registry.digest,
        "repositories": repositories,
    }


def _workspace_rebind_payload(
    old_workspace: dict[str, Any],
    new_workspace: dict[str, Any],
    *,
    failure_stage: str | None = None,
    error: str | None = None,
    published_files: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "old": old_workspace,
        "new": new_workspace,
        "failure_stage": failure_stage,
        "error": error,
        "published_files": list(published_files),
    }


def _workspace_rebind_failure(
    *,
    plan_dir: Path,
    session_ids: tuple[str, ...],
    old_workspace: dict[str, Any],
    new_workspace: dict[str, Any],
    stage: str,
    message: str,
    resume_command: str,
    reason: str = PREPARE_EXIT_REASON_WORKSPACE_REBIND_FAILED,
    steps: tuple[PrepareStep, ...] = (),
    blockers: tuple[PrepareBlocker, ...] = (),
    corrections: tuple[CorrectionOutcome, ...] = (),
    baseline_summary: dict[str, Any] | None = None,
) -> PrepareResult:
    if not steps:
        steps = (
            PrepareStep(
                PREPARE_STAGE_STRUCTURE,
                PREPARE_STEP_SKIPPED,
                "rebind mode: existing split directory reused",
            ),
            PrepareStep(
                PREPARE_STAGE_AUTHORING,
                PREPARE_STEP_SKIPPED,
                "rebind mode: no new split created",
            ),
            PrepareStep(stage, PREPARE_STEP_FAILED, message),
        )
    if not blockers:
        blockers = (PrepareBlocker(stage=stage, message=message),)
    return PrepareResult(
        ok=False,
        reason=reason,
        plan_dir=plan_dir,
        source_path=None,
        session_ids=session_ids,
        steps=steps,
        blockers=blockers,
        corrections=corrections,
        baseline=baseline_summary,
        resume_command=resume_command,
        workspace_rebind=_workspace_rebind_payload(
            old_workspace,
            new_workspace,
            failure_stage=stage,
            error=message,
        ),
        workspace=old_workspace,
    )
