"""Shared fixture for the pending audit catch-up tests."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_session_loop import (
    assurance_catchup,
    events,
    plans_files,
    state_abandonment,
)
from tests.support_asl_assurance_lifecycle import (
    FIXED_CLOCK,
    RUN_ID,
    _all_clear_reply,
    _RunHistory,
    _ScriptedAuditor,
)


class PendingAuditCatchupCase(_RunHistory, unittest.TestCase):
    """A run whose process died still gets audited, later and out of band."""

    #: What a run that died still owing its audit records for itself.
    OWED = {"state": "pending", "eligible": True}

    def _abandon(
        self,
        history: tuple[Path, Path, Path, Path],
        *,
        assurance: dict[str, object] | None = OWED,
        run_config: dict[str, object] | None = None,
    ) -> None:
        """Give the recorded run the abandoned ending its own process never wrote.

        Passing ``assurance=None`` writes the state an ASL that had no auditing
        would have left behind.
        """
        workspace, plan_dir, state_dir, _ = history
        state_path = state_dir / events.STATE_FILE_NAME
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        payload.update(
            {
                "run_id": RUN_ID,
                "plan_dir": str(plans_files.canonicalize_path(plan_dir)),
                # Old enough that the no-lock grace window has elapsed, which
                # is what proves the run is gone rather than starting up.
                "run_started_at": "2026-08-10T10:11:12+00:00",
                "run_finished_at": None,
                "run_config": {
                    "cwd": str(workspace),
                    "harness": "codex",
                    "audit_harness": "claude",
                    "audit_timeout": 30,
                    **(run_config or {}),
                },
            }
        )
        if assurance is not None:
            payload["assurance"] = assurance
        state_path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertTrue(
            state_abandonment.mark_run_abandoned(
                state_dir, lock_info=None, trigger="test"
            )
        )

    def _process(
        self,
        history: tuple[Path, Path, Path, Path],
        auditor: _ScriptedAuditor | None = None,
        **kwargs: object,
    ) -> assurance_catchup.CatchupReport:
        state_dir = history[2]
        return assurance_catchup.process_pending(
            state_dir=state_dir.parent,
            durable=False,
            now=lambda: FIXED_CLOCK,
            _run_harness_fn=auditor or self._auditor(history),
            **kwargs,
        )

    def _auditor(self, history: tuple[Path, Path, Path, Path]) -> _ScriptedAuditor:
        bundle = self._bundle(history, terminal_pending=True)
        return _ScriptedAuditor(_all_clear_reply(bundle.evidence[0].locator))
