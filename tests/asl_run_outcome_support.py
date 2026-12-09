# ruff: noqa: F401
"""Shared fixtures for the run_outcome boundary tests."""

from __future__ import annotations

import argparse
import ast
import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    events,
    plans_files,
    plans_models,
    plans_snapshot,
    run_outcome,
    run_payloads,
    run_selection,
    runner,
    state,
)
from tests.support import assert_no_runner_import, called_names, write_plan
from tests.support_base import RaisingStream as _RaisingStream
from tests.support_base import parse_cli_args as _parse
from tests.support_base import stderr_owners as _stderr_owners

RUN_ID = "20260903T000000Z-run-outcome"

#: The symbols this module took from the runner. The program's no-alias rule
#: says the runner keeps none of them behind, so a re-export added later to
#: rescue a stale patch target fails here rather than in review.
MOVED_FUNCTIONS = (
    "_state_error_reason",
    "_error_payload",
    "_print_model_effort_lines",
    "_commit_scope_label",
    "_print_commit_outcome_lines",
    "_last_commit",
    "_print_text_outcome",
    "_emit_run_payload",
)

#: Every call this boundary could make that outlives the process. Both halves
#: of this module are terminal -- `_error_payload` returns a dictionary its
#: caller persists, and the printers write only to the terminal -- so the
#: assertion below is a flat prohibition rather than the per-function map the
#: write-owning boundaries use.
DURABLE_WRITE_NAMES = frozenset(
    {
        "append_event",
        "append_progress_entry",
        "mkdir",
        "rename",
        "rmdir",
        "touch",
        "unlink",
        "utime",
        "write_bytes",
        "write_json_file",
        "write_state",
        "write_text",
    }
)

#: Keys the printer indexes on *every* payload it is handed, whatever the run
#: did. A payload missing one of these cannot be printed at all.
INDEXED_ALWAYS = frozenset({"plan_dir", "ok", "completed_sessions"})

#: Keys the printer indexes once it knows the run did not succeed. `reason` is
#: the failed spelling and `pause_reason`/`pause_message` the paused one; both
#: payloads carry all three because the printer picks the branch, not the
#: builder.
INDEXED_ON_FAILURE = frozenset({"reason", "pause_reason", "pause_message", "turns"})

#: Keys the printer indexes only after `payload["ok"]` proved true, which
#: `_error_payload` never does. Only the seeded payload has to carry these.
INDEXED_ON_SUCCESS = frozenset({"final_snapshot"})

#: Keys indexed only inside an `is not None` guard on the same key, so a
#: payload that omits them prints one line fewer rather than raising.
INDEXED_UNDER_GUARD = frozenset({"harness", "run_dir", "state_path", "events_path"})


def _bare_payload_reads(tree: ast.Module) -> set[str]:
    """Constant string keys ``_print_text_outcome`` reads off ``payload``.

    Only ``ast.Load`` subscripts count: a ``payload["x"] = ...`` in
    ``_error_payload`` is this module *writing* the shape, not depending on it.
    """
    printer = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_print_text_outcome"
    )
    keys: set[str] = set()
    for node in ast.walk(printer):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "payload"
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            keys.add(node.slice.value)
    return keys


class _PlanFixture:
    """A plan on disk plus the resolved paths the two payload sources need."""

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
        self.run_dir = self.plan_state / "runs" / RUN_ID
        self.lock_info = state.LockInfo(
            path=self.plan_state / state.LOCK_FILE_NAME,
            pid=123,
            plan_dir=str(plans_files.canonicalize_path(self.plan_dir)),
            created_at="2026-08-10T10:00:00+00:00",
            stale=False,
            reason="active",
            raw={},
        )

    def args(self, *tokens: str) -> argparse.Namespace:
        # `--harness claude` keeps the selection deterministic: the native model
        # payload for `codex`/`copilot` reads the developer's own config files.
        return _parse(
            [
                "run",
                str(self.plan_dir),
                "--state-dir",
                str(self.state_dir),
                "--harness",
                "claude",
                *tokens,
            ]
        )

    def snapshot(self) -> plans_models.PlanSnapshot:
        return plans_snapshot.inspect_plan(self.plan_dir)

    def seeded(self, *tokens: str) -> dict[str, Any]:
        """The payload a real run is born with, from `run_payloads`."""
        args = self.args(*tokens)
        return run_payloads._initial_payload(
            args=args,
            snapshot=self.snapshot(),
            state_dir=self.plan_state,
            run_dir=self.run_dir,
            event_path=self.plan_state / events.EVENTS_FILE_NAME,
            state_path=self.plan_state / events.STATE_FILE_NAME,
            lock_info=self.lock_info,
            cwd=self.root,
            run_id=RUN_ID,
            commit_mode=None,
            mailbox_activation=run_selection._mailbox_activation_payload(
                args, self.plan_dir
            ),
        )

    def error(
        self,
        *tokens: str,
        reason: str = "invalid-input",
        message: str = "boom",
        paused: bool = False,
        snapshot: plans_models.PlanSnapshot | None = None,
    ) -> dict[str, Any]:
        """The payload this module builds when no run was ever seeded."""
        return run_outcome._error_payload(
            self.args(*tokens),
            reason=reason,
            message=message,
            paused=paused,
            cwd=self.root,
            snapshot=snapshot,
        )
