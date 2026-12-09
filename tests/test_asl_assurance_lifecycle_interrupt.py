"""The terminalization coordinator: interrupts, aborts and the finalization phase."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    assurance_ledger,
    control_queue,
    events,
    harnesses,
    live_verification,
    readiness_gate,
    run_control,
    run_coordination_mailbox_poll,
    run_persistence,
    run_termination,
    supervisor_audit,
    turn_execution_constants,
)
from tests.support import read_jsonl
from tests.support_asl_assurance_lifecycle import (
    RUN_ID,
    _AuditorAbortedMidTurn,
    _fast_finalization,
    _ScriptedAuditor,
    _summary,
)
from tests.support_asl_assurance_lifecycle_coordinator import CoordinatorFixtures


class TerminalizationInterruptTests(CoordinatorFixtures, unittest.TestCase):
    """Interrupting or aborting the audit cancels only the audit."""

    def test_an_interrupted_audit_cancels_the_audit_and_nothing_else(self) -> None:
        """The outcome and the exit code were decided before the audit ran."""
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])

            def interrupt(plan: object, **kwargs: object):
                raise KeyboardInterrupt

            self._stage_outcome(payload, "paused")
            with mock.patch.object(supervisor_audit, "audit_terminal_run", interrupt):
                code = run_termination._terminalize_run(
                    exit_code=turn_execution_constants.INTERRUPTED_EXIT,
                    event_path=Path(str(payload["events_path"])),
                    payload=payload,
                    write_readiness_state=readiness_gate.write_readiness_state,
                    audit_context=self._context(payload),
                )

            self.assertEqual(turn_execution_constants.INTERRUPTED_EXIT, code)
            assurance = payload["assurance"]
            self.assertEqual("unavailable", assurance["state"])
            self.assertEqual(supervisor_audit.REASON_INTERRUPTED, assurance["reason"])
            # Terminalization still completed: the run has its terminal record.
            record = read_jsonl(Path(str(payload["events_path"])))[-1]
            self.assertEqual(events.RUN_FINISHED_EVENT, record["name"])
            self.assertEqual("unavailable", record["payload"]["assurance"]["state"])

    def test_an_interrupted_audit_turn_launches_no_second_attempt(self) -> None:
        """The production path: the harness absorbs the Ctrl+C and returns."""
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])
            auditor = _ScriptedAuditor("", interrupted=True)

            self._stage_outcome(payload, "complete")
            with mock.patch.object(harnesses, "run_harness", auditor):
                code = run_termination._terminalize_run(
                    exit_code=1,
                    event_path=Path(str(payload["events_path"])),
                    payload=payload,
                    write_readiness_state=readiness_gate.write_readiness_state,
                    audit_context=self._context(payload),
                )

            self.assertEqual(1, code)
            self.assertEqual(1, len(auditor.prompts))
            assurance = payload["assurance"]
            self.assertEqual("unavailable", assurance["state"])
            self.assertEqual(supervisor_audit.REASON_INTERRUPTED, assurance["reason"])
            self.assertEqual(
                ["interrupted"],
                [attempt["outcome"] for attempt in assurance["attempts"]],
            )
            record = read_jsonl(Path(str(payload["events_path"])))[-1]
            self.assertEqual(events.RUN_FINISHED_EVENT, record["name"])

    def test_the_finalization_phase_is_published_while_the_audit_runs(self) -> None:
        """Otherwise a run holding the lock for an audit looks like a hang."""
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])
            event_path = Path(str(payload["events_path"]))
            state_path = Path(str(payload["state_path"]))
            live: list[dict[str, object]] = []

            def record(plan: object, **kwargs: object):
                persisted = json.loads(state_path.read_text(encoding="utf-8"))
                live.append(
                    {
                        "finalization": persisted["active_finalization"],
                        "events": [item["name"] for item in read_jsonl(event_path)],
                    }
                )
                return _summary()

            self._stage_outcome(payload, "stopped")
            with mock.patch.object(supervisor_audit, "audit_terminal_run", record):
                run_termination._terminalize_run(
                    exit_code=0,
                    event_path=event_path,
                    payload=payload,
                    write_readiness_state=readiness_gate.write_readiness_state,
                    audit_context=self._context(payload),
                )

            self.assertEqual([events.FINALIZATION_STARTED_EVENT], live[0]["events"])
            published = live[0]["finalization"]
            assert isinstance(published, dict)
            self.assertEqual(RUN_ID, published["run_id"])
            self.assertEqual(
                live_verification.FINALIZATION_PHASE_ASSURANCE_AUDIT, published["phase"]
            )
            # No cancel signal was supplied, so this phase advertises itself as
            # visible but not cancellable.
            self.assertFalse(published["cancellable"])

            records = read_jsonl(event_path)
            self.assertEqual(
                [
                    events.FINALIZATION_STARTED_EVENT,
                    events.FINALIZATION_FINISHED_EVENT,
                    events.RUN_FINISHED_EVENT,
                ],
                [item["name"] for item in records],
            )
            self.assertFalse(records[1]["payload"]["cancelled"])
            self.assertIsNone(payload["active_finalization"])
            persisted = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertIsNone(persisted["active_finalization"])

    def test_an_abort_while_finalizing_cancels_the_audit_and_nothing_else(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            payload = self._payload(tmp_dir, ["--audit-harness", "claude"])
            payload["reason"] = "stopped"
            event_path = Path(str(payload["events_path"]))
            plan_dir = Path(str(payload["plan_dir"]))
            context = self._context(payload)
            abort = harnesses.AbortSignal()
            persistence = run_persistence._RunPersistence()
            mailbox_poll = run_coordination_mailbox_poll.MailboxPoll(
                plan_dir=plan_dir,
                state_dir_arg=str(tmp_dir / "state"),
                control_state=run_control.RunControlState(current_harness="codex"),
                seen_control_ids=set(),
                payload=payload,
                event_path=event_path,
                control_payload=dict(payload["control"]),
                persistence=persistence,
                run_control_lock=threading.Lock(),
                enabled=False,
            )
            mailbox_poll.set_abort(abort, finalization=True)

            def enqueue_abort() -> None:
                control_queue.append_command(
                    plan_dir,
                    control_queue.COMMAND_REQUEST_ABORT_TURN,
                    state_dir=tmp_dir / "state",
                    command_id="abort-during-finalization",
                )

            auditor = _AuditorAbortedMidTurn(enqueue_abort, "never read")
            self._stage_outcome(payload, "stopped")
            with (
                mock.patch.object(harnesses, "run_harness", auditor),
                mock.patch.object(
                    live_verification, "_LiveFinalization", _fast_finalization()
                ),
            ):
                code = run_termination._terminalize_run(
                    exit_code=0,
                    event_path=event_path,
                    payload=payload,
                    write_readiness_state=readiness_gate.write_readiness_state,
                    persistence=persistence,
                    audit_context=context,
                    cancel=abort,
                    poll=mailbox_poll,
                )

            self.assertEqual(0, code)
            self.assertEqual(1, len(auditor.prompts))
            actions = [
                item["payload"]["action"]
                for item in read_jsonl(event_path)
                if item["name"] == events.RUN_CONTROL_EVENT
            ]
            self.assertIn(events.RUN_CONTROL_ACTION_FINALIZATION_ABORT_HONORED, actions)
            # Cancelling the audit cancels only the audit.
            assurance = payload["assurance"]
            self.assertEqual("unavailable", assurance["state"])
            self.assertEqual(supervisor_audit.REASON_INTERRUPTED, assurance["reason"])
            self.assertEqual([], assurance["attempts"])
            ledger = assurance_ledger.read_ledger(state_dir=context.ledger_state_dir)
            self.assertEqual((), ledger.records)
            self.assertEqual("stopped", payload["reason"])
            self.assertTrue(payload["run_finished_at"])
            self.assertIsNone(payload["active_finalization"])
            finished = [
                item
                for item in read_jsonl(event_path)
                if item["name"] == events.FINALIZATION_FINISHED_EVENT
            ]
            self.assertTrue(finished[0]["payload"]["cancelled"])
            self.assertEqual(
                events.RUN_FINISHED_EVENT, read_jsonl(event_path)[-1]["name"]
            )


if __name__ == "__main__":
    unittest.main()
