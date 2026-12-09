"""Shared fixtures for the workspace test sections."""

from __future__ import annotations

from agent_session_loop import workspaces
from tests.support import DEFAULT_MULTI_REPO_SPECS


def make_registry(
    specs: tuple[tuple[str, str, str], ...] = DEFAULT_MULTI_REPO_SPECS,
) -> workspaces.RepositoryRegistry:
    return workspaces.RepositoryRegistry(
        tuple(
            workspaces.Repository(alias=alias, path=path, origin=origin)
            for alias, path, origin in specs
        )
    )
