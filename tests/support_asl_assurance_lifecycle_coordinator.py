"""Shared fixtures for the terminalization coordinator tests."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from agent_session_loop import (
    cli,
    events,
    plans_files,
    plans_snapshot,
    readiness_gate,
    run_coordination_terminal,
    run_payloads,
    run_selection,
    run_termination,
    state,
    supervisor_audit,
)
from agent_session_loop.assurance_models_summary import AuditRole
from tests.support import write_plan
from tests.support_asl_assurance_lifecycle import RUN_ID, _summary


class CoordinatorFixtures:
    """Mixin: build a run payload and drive the coordinator over it."""

    def _payload(self, tmp_dir: Path, tokens: list[str]) -> dict[str, object]:
        plan_dir = tmp_dir / "plan"
        write_plan(plan_dir, ("pending",))
        args = cli.build_parser().parse_args(["run", str(plan_dir), *tokens])
        plan_state = state.plan_state_dir(plan_dir, tmp_dir / "state")
        plan_state.mkdir(parents=True, exist_ok=True)
        lock_info = state.LockInfo(
            path=plan_state / state.LOCK_FILE_NAME,
            pid=123,
            plan_dir=str(plans_files.canonicalize_path(plan_dir)),
            created_at="2026-08-10T10:00:00+00:00",
            stale=False,
            reason="active",
            raw={},
        )
        return run_payloads._initial_payload(
            args=args,
            snapshot=plans_snapshot.inspect_plan(plan_dir),
            state_dir=plan_state,
            run_dir=plan_state / "runs" / RUN_ID,
            event_path=plan_state / events.EVENTS_FILE_NAME,
            state_path=plan_state / events.STATE_FILE_NAME,
            lock_info=lock_info,
            cwd=tmp_dir,
            run_id=RUN_ID,
            commit_mode=None,
            mailbox_activation=run_selection._mailbox_activation_payload(
                args, plan_dir
            ),
        )

    def _context(
        self, payload: dict[str, object]
    ) -> run_coordination_terminal.TerminalAuditContext:
        state_path = Path(str(payload["state_path"]))
        return run_coordination_terminal.TerminalAuditContext(
            plan=supervisor_audit.AuditPlan(
                config=supervisor_audit.AuditConfig(harness="claude"),
                role=AuditRole(
                    harness="claude",
                    implementation_harness="codex",
                    source="explicit",
                    timeout_seconds=30.0,
                ),
                state="pending",
                reason=None,
            ),
            run_dir=state_path.parent / "runs" / RUN_ID,
            state_dir=state_path.parent,
            plan_dir=Path(str(payload["plan_dir"])),
            workspace_root=state_path.parent,
            # Never the default root: reading the operator's real inbox would
            # make these assertions depend on the machine they run on.
            ledger_state_dir=state_path.parent.parent / "ledger",
        )

    def _stage_outcome(self, payload: dict[str, object], outcome: str) -> None:
        """Leave ``payload`` in the state the named ending would leave it in.

        The coordinator derives the ending from the run's own payload rather
        than taking it as an argument, so a fixture that wants a given ending
        has to say it the way a real run does.
        """
        if outcome == "paused":
            payload.update({"ok": False, "paused": True, "reason": "verify-failed"})
            return
        payload.update({"ok": True, "paused": False})
        if outcome == "dry-run":
            payload["reason"] = "dry-run"
        elif outcome in ("complete", "no-work"):
            payload["reason"] = "all-complete"
            payload["turns"] = [{"session_id": "1"}] if outcome == "complete" else []
        else:
            payload["reason"] = outcome

    def _terminalize(
        self,
        payload: dict[str, object],
        *,
        outcome: str,
        exit_code: int,
        summary: object = None,
    ) -> tuple[int, list[dict[str, object]]]:
        calls: list[dict[str, object]] = []

        def record(plan: object, **kwargs: object):
            calls.append(dict(kwargs))
            return _summary() if summary is None else summary

        self._stage_outcome(payload, outcome)
        with mock.patch.object(supervisor_audit, "audit_terminal_run", record):
            code = run_termination._terminalize_run(
                exit_code=exit_code,
                event_path=Path(str(payload["events_path"])),
                payload=payload,
                write_readiness_state=readiness_gate.write_readiness_state,
                audit_context=self._context(payload),
            )
        return code, calls
