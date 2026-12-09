"""Ordered repository review base section of a generated review session."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from . import (
    plans_errors,
    workspaces,
)

# Heading that delimits the repository base the runner owns and re-derives.
REVIEW_REPOSITORY_BASE_HEADING = "## Ordered repository review base"


def _repository_review_base_lines(
    workspace: workspaces.ResolvedWorkspace,
    review_bases: Sequence[Mapping[str, Any]],
) -> list[str]:
    lines = [
        REVIEW_REPOSITORY_BASE_HEADING,
        "",
        (
            "Review all repositories as one system while keeping every path "
            "qualified as `Alias:path`. The base below records the HEAD and "
            "pre-existing dirty paths the review started from."
        ),
        "",
    ]
    bases_by_alias = {
        str(item.get("alias")): item
        for item in review_bases
        if isinstance(item, Mapping)
    }
    for repository in workspace.repositories:
        base = bases_by_alias.get(repository.alias, {})
        head = base.get("head") or "(unborn HEAD)"
        dirty_paths = base.get("dirty_paths") or ()
        lines.append(
            f"- `{repository.alias}`: path `{repository.repository.path}`; "
            f"origin `{repository.origin}`; HEAD `{head}`."
        )
        if dirty_paths:
            lines.append("  - Pre-existing dirty paths:")
            lines.extend(f"    - `{path}`" for path in dirty_paths)
        else:
            lines.append("  - Pre-existing dirty paths: (none)")
    lines.append("")
    return lines


def refreshed_review_repository_base(
    text: str,
    workspace: workspaces.ResolvedWorkspace,
    review_bases: Sequence[Mapping[str, Any]],
) -> str:
    """Replace the generated review's repository base before execution."""
    lines = text.split("\n")
    if REVIEW_REPOSITORY_BASE_HEADING not in lines:
        raise plans_errors.PlanError(
            "repository-aware generated review is missing its ordered "
            "repository review base"
        )
    start = lines.index(REVIEW_REPOSITORY_BASE_HEADING)
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if lines[index].startswith("## ")
        ),
        len(lines),
    )
    return "\n".join(
        [
            *lines[:start],
            *_repository_review_base_lines(workspace, review_bases),
            *lines[end:],
        ]
    )
