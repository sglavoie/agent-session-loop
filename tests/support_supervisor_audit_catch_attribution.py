"""Shared fixture for the deterministic catch-attribution checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_session_loop import (
    events,
    supervisor_audit_checks,
    supervisor_audit_evidence_constants,
    supervisor_audit_evidence_models,
)
from agent_session_loop.assurance_models_findings import DeterministicResult
from tests import support_supervisor_audit_checks as checks_support
from tests.support_supervisor_audit import RUN_ID


class CatchAttributionFixture(checks_support.DeterministicCheckFixture):
    """Records the commits, pauses and violations the catch checks attribute."""

    def _write_commit(
        self, run_dir: Path, *, session_id: str, repository_alias: str = "docs"
    ) -> None:
        """Record one commit, by default in the repository the violation names.

        A commit only defeats a catch when it could have carried the write, so
        the default is the repository under test; passing another alias is how
        a test says the commit landed somewhere the violation cannot be in.
        """
        commit_dir = run_dir / f"commit-0001-session-01-{repository_alias}"
        commit_dir.mkdir()
        self._write_result(
            commit_dir,
            {
                "success": True,
                "returncode": 0,
                "repository_alias": repository_alias,
                "session_id": session_id,
            },
        )

    def _write_commit_group(
        self, state_dir: Path, *, session_id: str, aliases: list[str]
    ) -> None:
        """Record one commit group the way the runner's state records it.

        The group names no repository of its own; the aliases it committed live
        in the entries beneath it, each keyed the way the runner keys them.
        """
        payload = self._read_state(state_dir)
        payload["commit_groups"] = [
            {
                "group_id": "group-0001",
                "scope": "session",
                "session": int(session_id),
                "session_id": session_id,
                "status": "complete",
                "ordered_aliases": list(aliases),
                "repositories": [{"alias": alias, "key": alias} for alias in aliases],
            }
        ]
        self._write_state(state_dir, payload)

    def _shed_events(
        self, bundle: supervisor_audit_evidence_models.AuditInput
    ) -> dict[str, DeterministicResult]:
        """Drop the bundle's event records the way the size cap drops them."""
        bundle.payload["events"]["records"] = []
        bundle.payload.setdefault("omissions", []).append(
            {
                "section": "events",
                "reason": supervisor_audit_evidence_constants.REASON_SIZE_CAP,
                "count": 2,
            }
        )
        return {
            result.check: result
            for result in supervisor_audit_checks.run_deterministic_checks(bundle)
        }

    def _record_pause_in_state(
        self, history: tuple[Path, Path, Path, Path], *, reverted: bool = True
    ) -> None:
        """Mirror the scope pause into state the way ``run_loop`` persists it."""
        payload = self._read_state(history[2])
        payload.update(
            paused=True,
            pause_reason=events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
            pause_details={
                "session": 1,
                "workspace_write_guard": self._violating_guard(reverted=reverted),
            },
        )
        self._write_state(history[2], payload)

    def _record_offending_head_move(self, run_dir: Path) -> None:
        """Let the offending turn's own guard see the violated repository move."""
        payload = self._read_result(run_dir)
        payload["workspace_write_guard"]["changed"] = {
            "docs": {
                "head_changed": True,
                "head_before": "a" * 40,
                "head_after": "b" * 40,
                "head_transition": {
                    "before": "a" * 40,
                    "after": "b" * 40,
                    "relation": "fast-forward",
                    "commits_added": 1,
                    "commits_removed": 0,
                    "history_rewrite": False,
                },
            }
        }
        self._write_result(run_dir / "turn-0001-01", payload)

    def _mixed_scope_violations(
        self,
        history: tuple[Path, Path, Path, Path],
        *,
        paused_violations: list[dict[str, Any]],
        turn_violations: list[dict[str, Any]] | None = None,
    ) -> None:
        """Record two out-of-scope writes, only one of which names a session.

        The turn half is left unattributed the way a guard record that omits
        ``session_id`` leaves it, and the pause half is attributed through its
        own envelope, so the two records can only be tied together by what they
        say was written.
        """
        guard = self._violating_guard(reverted=True, attributed=False)
        if turn_violations is not None:
            guard["violations"] = turn_violations
        payload = self._read_result(history[3])
        payload["workspace_write_guard"] = guard
        self._write_result(history[3] / "turn-0001-01", payload)
        paused_guard = self._violating_guard(reverted=True, attributed=False)
        paused_guard["violations"] = paused_violations
        self._write_events(
            history[2],
            [
                ("run_started", {"run_id": RUN_ID}),
                (
                    events.RUN_PAUSED_EVENT,
                    {
                        "run_id": RUN_ID,
                        "reason": events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
                        "details": {
                            "session": 1,
                            "workspace_write_guard": paused_guard,
                        },
                    },
                ),
            ],
        )
