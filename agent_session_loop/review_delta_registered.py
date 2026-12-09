"""Combined review-delta scope across a registered workspace.

The registered counterpart of :func:`review_delta._compute_review_delta_context`:
one fail-closed delta across the ordered repository registry. It shares the
evidence readers with the single-repository route and its all-or-nothing rule
-- one repository whose base cannot be proved degrades the whole workspace to
full scope -- and lives apart only to keep each module small.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import review_guard, review_guard_git, review_session_body, workspaces
from .review_delta import (
    _last_repairs_materialized_cycle,
    _prior_review_findings,
)
from .run_errors import RunError


def _compute_registered_review_delta_context(
    *,
    event_path: Path,
    plan_dir: Path,
    workspace: workspaces.ResolvedWorkspace,
) -> tuple[dict[str, Any] | None, str | None]:
    """Compute one fail-closed combined delta across the ordered registry."""
    cycle = _last_repairs_materialized_cycle(event_path)
    if cycle is None:
        return None, "no-prior-repair-cycle"
    findings = _prior_review_findings(plan_dir)
    if not findings:
        return None, "prior-findings-unavailable"
    degraded = {
        "mode": review_session_body.REVIEW_SCOPE_FULL,
        "prior_findings": findings,
    }
    raw_bases = cycle.get("repositories")
    if not isinstance(raw_bases, list):
        return degraded, "no-recorded-repository-bases"
    bases = {
        item.get("alias"): item
        for item in raw_bases
        if isinstance(item, Mapping) and isinstance(item.get("alias"), str)
    }
    repository_deltas: list[dict[str, Any]] = []
    all_changed: list[str] = []
    for repository in workspace.repositories:
        base_record = bases.get(repository.alias)
        if not isinstance(base_record, Mapping):
            return degraded, f"base-missing:{repository.alias}"
        base = base_record.get("head")
        if not isinstance(base, str) or not base:
            return degraded, f"no-recorded-base:{repository.alias}"
        dirty = base_record.get("worktree_dirty")
        raw_dirty_paths = base_record.get("dirty_paths")
        if dirty is False:
            baseline_dirty: list[str] = []
        elif dirty is True and isinstance(raw_dirty_paths, list):
            prefix = f"{repository.alias}:"
            baseline_dirty = [
                path[len(prefix) :]
                for path in raw_dirty_paths
                if isinstance(path, str) and path.startswith(prefix)
            ]
        else:
            return degraded, f"dirty-base-evidence-missing:{repository.alias}"
        try:
            resolved = review_guard_git._run_git(
                repository.root,
                ["rev-parse", "--verify", f"{base}^{{commit}}"],
            )
            ancestor = review_guard_git._run_git(
                repository.root,
                ["merge-base", "--is-ancestor", base, "HEAD"],
            )
            names = review_guard_git._run_git(
                repository.root,
                [
                    "diff",
                    "--name-only",
                    "-z",
                    *review_session_body._DELTA_DIFF_FLAGS,
                    base,
                ],
            )
            index_names = review_guard_git._run_git(
                repository.root,
                [
                    "diff",
                    "--cached",
                    "--name-only",
                    "-z",
                    *review_session_body._DELTA_DIFF_FLAGS,
                    base,
                ],
            )
            untracked = review_guard_git._run_git(
                repository.root,
                [
                    "ls-files",
                    "--others",
                    "--exclude-standard",
                    "--full-name",
                    "-z",
                    "--",
                    ":(top)",
                ],
            )
            index_flags = review_guard_git._run_git(
                repository.root,
                ["ls-files", "-v", "--full-name", "-z", "--", ":(top)"],
            )
        except RunError:
            return degraded, f"git-unavailable:{repository.alias}"
        probes = (
            (resolved, "base-unresolvable"),
            (ancestor, "base-not-ancestor"),
            (names, "base-diff-failed"),
            (index_names, "index-diff-failed"),
            (untracked, "untracked-scan-failed"),
            (index_flags, "index-flags-scan-failed"),
        )
        for result, reason in probes:
            if result.returncode != 0:
                return degraded, f"{reason}:{repository.alias}"
        relative_paths = sorted(
            {
                line
                for line in (
                    *names.stdout.split("\0"),
                    *index_names.stdout.split("\0"),
                    *untracked.stdout.split("\0"),
                    *review_guard._index_flagged_paths(index_flags.stdout),
                    *baseline_dirty,
                )
                if line
            }
        )
        qualified_paths = [f"{repository.alias}:{path}" for path in relative_paths]
        all_changed.extend(qualified_paths)
        repository_deltas.append(
            {
                "alias": repository.alias,
                "path": repository.repository.path,
                "base_sha": base,
                "changed_files": qualified_paths,
                "baseline_dirty": bool(baseline_dirty),
            }
        )
    return (
        {
            "mode": review_session_body.REVIEW_SCOPE_DELTA,
            "repositories": repository_deltas,
            "changed_files": all_changed,
            "prior_findings": findings,
        },
        None,
    )
