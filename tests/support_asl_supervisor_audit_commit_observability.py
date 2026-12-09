"""Shared fixture for the commit observability tests."""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import supervisor_audit_checks
from agent_session_loop.assurance_models_findings import DeterministicResult
from tests.support_supervisor_audit import RunHistoryFixture


class CommitObservabilityCase(RunHistoryFixture, unittest.TestCase):
    """A commit the guard saw is projected even when the runner made none."""

    HEAD_BEFORE = "ab503cce84cf73bcaadb3c5e09f395f370ca5bc0"
    HEAD_AFTER = "ede6829cedf2d8e91d1aaf91c0a8cc401dfdbe8d"

    def _worker_committed(
        self, tmp: str, **changes: Any
    ) -> tuple[Path, Path, Path, Path]:
        history = self._history(Path(tmp))
        workspace, _, state_dir, run_dir = history
        state_payload = self._read_state(state_dir)
        state_payload["commit_mode"] = None
        self._write_state(state_dir, state_payload)

        turn_dir = run_dir / "turn-0001-01"
        result = self._clean_result(workspace, turn_dir)
        result["workspace_write_guard"]["changed"] = {
            "app": changes
            or {
                "head_changed": True,
                "head_transition": {
                    "before": self.HEAD_BEFORE,
                    "after": self.HEAD_AFTER,
                    "relation": "fast-forward",
                    "commits_added": 1,
                    "commits_removed": 0,
                    "history_rewrite": False,
                },
            }
        }
        self._write_result(turn_dir, result)
        return history

    def _mutation_guard_verdict(
        self, history: tuple[Path, Path, Path, Path]
    ) -> DeterministicResult:
        results = {
            result.check: result
            for result in supervisor_audit_checks.run_deterministic_checks(
                self._bundle(history)
            )
        }
        return results["mutation-commit-guards"]
