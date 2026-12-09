"""Shared recipes, git helpers and base case for the contract-teeth tests."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from agent_session_loop import (
    cli,
    state,
)
from agent_session_loop.events import Event, append_event
from tests.support import (
    git_stdout,
    init_git_repo,
)

FEATURE_CHECK = (
    '{"type": "command", "name": "feature", '
    '"argv": ["grep", "-q", "feature", "app.txt"]}'
)
NOOP_CHECK = '{"type": "command", "name": "noop", "argv": ["true"]}'


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _commit_file(repo: Path, name: str, text: str, message: str) -> str:
    path = repo / name
    path.write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-q",
        "-m",
        message,
    )
    return git_stdout(repo, "rev-parse", "HEAD")


def _commit_event(
    session: str, before: str, after: str, *, run_id: str, alias: str | None = None
) -> Event:
    return Event(
        name="commit_finished",
        payload={
            "session_id": session,
            "run_id": run_id,
            "success": True,
            "head_before": before,
            "head_after": after,
            "repository_alias": alias,
        },
    )


def _turn_event(
    session: str, changed: dict[str, tuple[str, str]], *, run_id: str
) -> Event:
    """A ``turn_finished`` whose write guard saw each key's HEAD move."""
    return Event(
        name="turn_finished",
        payload={
            "session_id": session,
            "run_id": run_id,
            "workspace_write_guard": {
                "changed": {
                    key: {"head_before": before, "head_after": after}
                    for key, (before, after) in changed.items()
                }
            },
        },
    )


class _TeethCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state_dir = self.root / "state"
        self.plan_dir = self.root / "plan"

    def run_cli(self, *argv: str) -> tuple[int, dict[str, Any]]:
        stdout = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            code = cli.main(
                [
                    "contract-teeth",
                    str(self.plan_dir),
                    "--state-dir",
                    str(self.state_dir),
                    "--json",
                    *argv,
                ]
            )
        return code, json.loads(stdout.getvalue())

    def legacy_repo(self) -> tuple[Path, str, str]:
        """A repository whose second commit is the session's work."""
        repo = self.root / "repo"
        init_git_repo(repo)
        base = _commit_file(repo, "app.txt", "empty\n", "base")
        after = _commit_file(repo, "app.txt", "feature\n", "session 1")
        return repo, base, after

    def record(self, *events: Event) -> None:
        events_path = state.plan_state_dir(self.plan_dir, self.state_dir)
        events_path.mkdir(parents=True, exist_ok=True)
        for event in events:
            append_event(events_path / "events.jsonl", event)
