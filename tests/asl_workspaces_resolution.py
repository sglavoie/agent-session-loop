"""Workspace resolution tests."""

from __future__ import annotations

import dataclasses
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    workspaces,
)
from tests.support import (
    DEFAULT_MULTI_REPO_SPECS,
    init_git_repo,
    init_multi_repo_workspace,
)

from .asl_workspaces_support import make_registry
from .support_base import load_section_tests


class WorkspaceResolutionTests(unittest.TestCase):
    def test_resolution_accepts_matching_non_default_port_origin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace_root = Path(tmp) / "workspace"
            repository_root = workspace_root / "svc"
            init_git_repo(repository_root)
            origin = "ssh://git@code.internal:2222/org/svc.git"
            subprocess.run(
                ["git", "remote", "add", "origin", origin],
                cwd=repository_root,
                text=True,
                capture_output=True,
                check=True,
            )

            resolved = workspaces.resolve_workspace(
                workspace_root, make_registry((("SVC", "svc", origin),))
            )

            self.assertEqual("code.internal:2222/org/svc", resolved.get("SVC").origin)

    def test_resolves_sibling_repositories_and_builds_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace_root = Path(tmp) / "workspace"
            repositories = init_multi_repo_workspace(workspace_root)
            completed = subprocess.run(
                ["git", "-C", str(workspace_root), "rev-parse", "--show-toplevel"],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(0, completed.returncode)

            resolved = workspaces.resolve_workspace(workspace_root, make_registry())

            self.assertEqual(workspace_root.resolve(), resolved.root)
            self.assertEqual(("SVC", "OAK", "OWL", "Kiln"), resolved.registry.aliases)
            self.assertEqual(repositories["OAK"].resolve(), resolved.get("OAK").root)
            self.assertEqual(make_registry().digest, resolved.binding.registry_digest)
            with self.assertRaises(dataclasses.FrozenInstanceError):
                resolved.binding.workspace_root = "changed"  # type: ignore[misc]

    def test_resolution_does_not_retain_origin_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace_root = Path(tmp) / "workspace"
            repositories = init_multi_repo_workspace(
                workspace_root, (DEFAULT_MULTI_REPO_SPECS[0],)
            )
            subprocess.run(
                [
                    "git",
                    "remote",
                    "set-url",
                    "origin",
                    "https://token:secret@github.com/tundra/SVC.git",
                ],
                cwd=repositories["SVC"],
                text=True,
                capture_output=True,
                check=True,
            )

            resolved = workspaces.resolve_workspace(
                workspace_root, make_registry((DEFAULT_MULTI_REPO_SPECS[0],))
            )

            self.assertEqual("github.com/tundra/SVC", resolved.get("SVC").origin)

    def test_resolution_rejects_nested_non_top_level_and_origin_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace_root = Path(tmp) / "workspace"
            repositories = init_multi_repo_workspace(
                workspace_root, (DEFAULT_MULTI_REPO_SPECS[0],)
            )
            nested = repositories["SVC"] / "nested"
            nested.mkdir()
            nested_registry = make_registry(
                (("SVC", "tundra_svc/nested", DEFAULT_MULTI_REPO_SPECS[0][2]),)
            )
            with self.assertRaisesRegex(workspaces.WorkspaceError, "top-level"):
                workspaces.resolve_workspace(workspace_root, nested_registry)

            mismatch = make_registry(
                (("SVC", "tundra_svc", "git@github.com:other/project.git"),)
            )
            with self.assertRaisesRegex(workspaces.WorkspaceError, "does not match"):
                workspaces.resolve_workspace(workspace_root, mismatch)

    def test_resolution_rejects_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace_root = root / "workspace"
            workspace_root.mkdir()
            outside = root / "outside"
            init_git_repo(outside)
            subprocess.run(
                ["git", "remote", "add", "origin", "git@github.com:org/outside.git"],
                cwd=outside,
                text=True,
                capture_output=True,
                check=True,
            )
            (workspace_root / "linked").symlink_to(outside, target_is_directory=True)
            registry = make_registry(
                (("Outside", "linked", "git@github.com:org/outside.git"),)
            )

            with self.assertRaisesRegex(workspaces.WorkspaceError, "outside"):
                workspaces.resolve_workspace(workspace_root, registry)

    def test_resolution_rejects_symlinked_repository_inside_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace_root = Path(tmp) / "workspace"
            repository_root = workspace_root / "real" / "repository"
            init_git_repo(repository_root)
            origin = "git@github.com:org/repository.git"
            subprocess.run(
                ["git", "remote", "add", "origin", origin],
                cwd=repository_root,
                text=True,
                capture_output=True,
                check=True,
            )
            (workspace_root / "linked").symlink_to(
                workspace_root / "real", target_is_directory=True
            )
            registry = make_registry((("Repo", "linked/repository", origin),))

            with self.assertRaisesRegex(
                workspaces.WorkspaceError,
                "repository Repo path must not traverse a symlink",
            ):
                workspaces.resolve_workspace(workspace_root, registry)


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load only test cases defined in this focused section."""
    return load_section_tests(loader, __name__)


if __name__ == "__main__":
    unittest.main()
