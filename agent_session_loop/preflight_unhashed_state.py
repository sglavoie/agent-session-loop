"""Checks for the plan state that the readiness hash does not cover."""

from __future__ import annotations

from pathlib import Path

from . import (
    workspaces,
)
from .plans_errors import PlanError
from .plans_files import canonicalize_path
from .plans_models import PlanSnapshot
from .plans_registry import read_repository_registry
from .preflight_baseline_checks import _check_baselines, _check_progress_journal
from .preflight_context import (
    _resolve_preflight_context,
)
from .preflight_footprint import (
    _check_repository_footprint,
    _check_repository_intent,
)
from .preflight_models import PreflightFinding, _finding
from .preflight_session_checks import (
    _check_session_contracts,
)
from .verification_models import VerificationContext

_PREFLIGHT_REGISTRY_UNSET = object()


def run_unhashed_state_checks(
    plan_dir: str | Path,
    *,
    snapshot: PlanSnapshot,
    cwd: str | Path | None = None,
    repository_registry: workspaces.RepositoryRegistry
    | None
    | object = _PREFLIGHT_REGISTRY_UNSET,
    context: VerificationContext | None = None,
) -> tuple[PreflightFinding, ...]:
    """Check the plan state that ``stable_readiness_sha256`` does not cover.

    ``progress.md`` and ``baseline-results.json`` are deliberately outside the
    readiness hash, so a matching SHA proves nothing about them. A caller that
    accepts a :func:`run_resume_preflight` report has to confirm them here or
    it silently drops the runner's progress auto-repair and its
    stale-baseline gate. Completion contracts are re-parsed because the
    baseline check needs them and a malformed contract must stay fail-closed.
    The repository footprint is rechecked for the same reason: the readiness
    hash covers the plan, not the ``cwd`` the run binds it to.

    Any returned finding means the reduced report cannot stand in for a full
    one, so the caller falls back to :func:`run_preflight`.
    """
    canonical_dir = canonicalize_path(plan_dir)
    if repository_registry is _PREFLIGHT_REGISTRY_UNSET:
        try:
            resolved_registry = read_repository_registry(canonical_dir)
        except PlanError as error:
            return (
                _finding(
                    "red",
                    "repository-registry",
                    str(error),
                    path=str(canonical_dir / "manifest.md"),
                ),
            )
    elif repository_registry is None or isinstance(
        repository_registry,
        workspaces.RepositoryRegistry,
    ):
        resolved_registry = repository_registry
    else:
        raise TypeError("repository_registry must be a RepositoryRegistry or None")
    workspace_findings: tuple[PreflightFinding, ...] = ()
    verification_context = context
    if verification_context is None:
        verification_context, workspace_findings, _repositories = (
            _resolve_preflight_context(
                plan_dir=canonical_dir,
                cwd=cwd,
                registry=resolved_registry,
            )
        )
    contract_findings, contracts_by_session = _check_session_contracts(
        snapshot,
        resolved_registry,
    )
    footprint_findings: tuple[PreflightFinding, ...] = ()
    intent_findings: tuple[PreflightFinding, ...] = ()
    if cwd is not None:
        footprint_findings, _footprint = _check_repository_footprint(
            contracts_by_session,
            snapshot,
            cwd,
            resolved_registry,
            canonical_dir,
        )
        intent_findings, _intent = _check_repository_intent(
            contracts_by_session,
            snapshot,
            cwd,
            resolved_registry,
            canonical_dir,
        )
    baseline_findings: tuple[PreflightFinding, ...] = ()
    if resolved_registry is None or verification_context is not None:
        baseline_findings = _check_baselines(
            contracts_by_session,
            cwd,
            snapshot,
            plan_dir=canonical_dir,
            context=verification_context,
        )
    return (
        workspace_findings
        + contract_findings
        + footprint_findings
        + intent_findings
        + _check_progress_journal(snapshot)
        + baseline_findings
    )
