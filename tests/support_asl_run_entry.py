"""Shared fixture for the `agent_session_loop.run_entry` boundary tests."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from agent_session_loop import events, run_entry, state
from tests.support import write_plan
from tests.support_base import parse_cli_args as _parse


class EntryFixture:
    """A plan on disk plus the fake locked run the entry point calls."""

    def __init__(self, case: unittest.TestCase, statuses: tuple[str, ...]) -> None:
        tmp = tempfile.TemporaryDirectory()
        case.addCleanup(tmp.cleanup)
        # Resolve the temp root: `plans_snapshot.inspect_plan` canonicalizes the macOS
        # `/var/folders/...` symlink and a later path comparison would differ.
        self.root = Path(tmp.name).resolve()
        self.plan_dir = self.root / "plan"
        write_plan(self.plan_dir, statuses)
        self.state_dir = self.root / "state"
        self.plan_state = state.plan_state_dir(self.plan_dir, self.state_dir)
        self.calls: list[dict[str, Any]] = []

    def tokens(self, *extra: str) -> list[str]:
        # `--harness claude` keeps the selection deterministic: the native model
        # payload for `codex`/`copilot` reads the developer's own config files.
        return [
            "run",
            str(self.plan_dir),
            "--state-dir",
            str(self.state_dir),
            "--harness",
            "claude",
            "--json",
            *extra,
        ]

    def locked(
        self,
        *,
        result: tuple[int, dict[str, Any]] = (0, {"ok": True}),
        raises: BaseException | None = None,
    ):
        def _run_locked(**kwargs: Any) -> tuple[int, dict[str, Any]]:
            self.calls.append(kwargs)
            if raises is not None:
                raise raises
            code, payload = result
            return code, {"plan_dir": str(self.plan_dir), **payload}

        return _run_locked

    def run(self, *extra: str, **locked_kwargs: Any) -> tuple[int, dict[str, Any]]:
        """Drive the entry point end to end and return its code and payload."""
        tokens = self.tokens(*extra)
        args = _parse(tokens)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = run_entry.run_from_args(
                args,
                run_argv=tokens[1:],
                run_locked=self.locked(**locked_kwargs),
            )
        return code, json.loads(out.getvalue())

    def write_state_payload(self, payload: dict[str, Any]) -> Path:
        self.plan_state.mkdir(parents=True, exist_ok=True)
        path = self.plan_state / events.STATE_FILE_NAME
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path
