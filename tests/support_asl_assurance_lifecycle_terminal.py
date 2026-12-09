"""Shared fixture for the terminal-audit lifecycle test modules."""

from __future__ import annotations

import unittest
from pathlib import Path

from agent_session_loop import supervisor_audit
from agent_session_loop.assurance_models_summary import AuditRole
from tests.support_asl_assurance_lifecycle import (
    FIXED_CLOCK,
    RUN_ID,
    _all_clear_reply,
    _RunHistory,
    _ScriptedAuditor,
)


class TerminalAuditFixture(_RunHistory, unittest.TestCase):
    """Plan, audit and auditor builders for ``audit_terminal_run`` tests."""

    def _plan(self, *, enabled: bool = True, role: bool = True):
        config_values = supervisor_audit.AuditConfig(
            enabled=enabled, harness="claude" if role else None, timeout_seconds=30
        )
        if not enabled:
            return supervisor_audit.AuditPlan(
                config=config_values,
                role=None,
                state="skipped",
                reason=supervisor_audit.REASON_OPTED_OUT,
            )
        if not role:
            return supervisor_audit.AuditPlan(
                config=config_values,
                role=None,
                state="unavailable",
                reason=supervisor_audit.REASON_NO_INDEPENDENT_ROLE,
            )
        return supervisor_audit.AuditPlan(
            config=config_values,
            role=AuditRole(
                harness="claude",
                implementation_harness="codex",
                source="explicit",
                timeout_seconds=30.0,
            ),
            state="pending",
            reason=None,
        )

    def _audit(
        self,
        history: tuple[Path, Path, Path, Path],
        auditor: _ScriptedAuditor | None = None,
        *,
        plan: object = None,
    ):
        workspace, plan_dir, state_dir, run_dir = history
        return supervisor_audit.audit_terminal_run(
            self._plan() if plan is None else plan,
            run_id=RUN_ID,
            run_dir=run_dir,
            state_dir=state_dir,
            plan_dir=plan_dir,
            workspace_root=workspace,
            repositories=("app",),
            ledger_state_dir=state_dir.parent,
            durable=False,
            now=lambda: FIXED_CLOCK,
            _run_harness_fn=auditor or _ScriptedAuditor("not json"),
        )

    def _auditor(self, history: tuple[Path, Path, Path, Path]) -> _ScriptedAuditor:
        bundle = self._bundle(history, terminal_pending=True)
        return _ScriptedAuditor(_all_clear_reply(bundle.evidence[0].locator))

    def _mutating_auditor(
        self, history: tuple[Path, Path, Path, Path]
    ) -> _ScriptedAuditor:
        """An auditor that writes into the workspace it may only read."""
        workspace = history[0]
        reply = _all_clear_reply(
            self._bundle(history, terminal_pending=True).evidence[0].locator
        )

        class _MutatingAuditor(_ScriptedAuditor):
            def __call__(self, name: str, **kwargs: object):
                (workspace / "app" / "sneaked.txt").write_text(
                    "written by the auditor\n", encoding="utf-8"
                )
                return super().__call__(name, **kwargs)

        return _MutatingAuditor(reply)
