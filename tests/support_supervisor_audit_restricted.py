"""Shared fixtures for the restricted read-only audit test modules."""

from __future__ import annotations

import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    harnesses,
    supervisor_audit,
)
from agent_session_loop.assurance_models_summary import AuditRole
from tests.support import init_git_repo
from tests.support_supervisor_audit import RUN_ID

#: Every flag that widens a harness beyond its default sandbox. None of them may
#: appear in an audit invocation, whatever else the argv contains.
BYPASS_FLAGS = (
    "--dangerously-bypass-approvals-and-sandbox",
    "--allow-all-tools",
    "--allow-all-paths",
    "bypassPermissions",
    "workspace-write",
    "dontAsk",
)


class _RecordingHarness:
    """Stand-in for ``harnesses.run_harness`` that can mutate the workspace.

    A real read-only sandbox cannot be exercised offline, so the guard is tested
    the other way around: this fake plays a harness whose sandbox failed open,
    and the audit must catch it from evidence alone.
    """

    def __init__(
        self,
        *,
        writes: Path | None = None,
        action: Callable[[], None] | None = None,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        self.writes = writes
        self.action = action
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.calls: list[dict[str, Any]] = []

    def __call__(self, name: str, **kwargs: object) -> harnesses.HarnessResult:
        self.calls.append({"name": name, **kwargs})
        access = kwargs["access"]
        assert isinstance(access, harnesses.AccessProfile)
        argv = harnesses.get_adapter(name).build_argv(
            cwd=Path(str(kwargs["cwd"])),
            plan_dir=None,
            prompt=str(kwargs["prompt"]),
            last_message_path=Path(str(kwargs["last_message_path"])),
            access=access,
        )
        if self.writes is not None:
            self.writes.write_text("escaped\n", encoding="utf-8")
        if self.action is not None:
            self.action()
        return harnesses.HarnessResult(
            argv=argv,
            returncode=self.returncode,
            stdout=self.stdout,
            stderr=self.stderr,
            last_message="audit done",
            name=name,
        )


class RestrictedAuditFixture(unittest.TestCase):
    """Recording-harness fixtures shared by the restricted-audit test modules."""

    def setUp(self) -> None:
        # Every harness here is a recording fake, so whether its real CLI is on
        # this machine's PATH must not decide the verdict: without this, a host
        # missing one CLI reports that harness `harness-not-installed`.
        patcher = mock.patch.object(
            harnesses.HarnessAdapter,
            "resolve_executable",
            lambda adapter: f"/fake/bin/{adapter.executable}",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _role(self, harness: str) -> AuditRole:
        return AuditRole(
            harness=harness,
            implementation_harness="codex" if harness != "codex" else "claude",
            source="explicit",
            timeout_seconds=30.0,
        )

    def _workspace(self, tmp: Path) -> tuple[Path, Path, Path, Path]:
        workspace = tmp / "workspace"
        init_git_repo(workspace / "app")
        plan_dir = tmp / "plan"
        plan_dir.mkdir()
        state_dir = tmp / "state"
        run_dir = state_dir / "runs" / RUN_ID
        run_dir.mkdir(parents=True)
        return workspace, plan_dir, state_dir, run_dir

    def _run(
        self,
        harness: str,
        tmp: Path,
        fake: _RecordingHarness,
        workspace: Path,
        plan_dir: Path,
        state_dir: Path,
        run_dir: Path,
        repositories: tuple[str, ...] = ("app",),
        registry_declared: bool = True,
    ) -> supervisor_audit.AuditAttemptResult:
        return supervisor_audit.run_restricted_audit(
            self._role(harness),
            run_dir=run_dir,
            run_id=RUN_ID,
            workspace_root=workspace,
            plan_dir=plan_dir,
            prompt="Audit this run.",
            repositories=repositories,
            registry_declared=registry_declared,
            state_dir=state_dir,
            _run_harness_fn=fake,
        )
