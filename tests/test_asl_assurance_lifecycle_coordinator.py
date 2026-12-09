"""The terminalization coordinator: ordering, exit codes and the audit verdict."""

from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    assurance_models_findings,
    events,
    readiness_gate,
    run_termination,
    run_termination_terminal,
    runner,
    supervisor_audit,
    turn_execution_constants,
    verification_transitions,
)
from tests.support import read_jsonl
from tests.support_asl_assurance_lifecycle import _summary
from tests.support_asl_assurance_lifecycle_coordinator import CoordinatorFixtures


class TerminalizationCoordinatorTests(CoordinatorFixtures, unittest.TestCase):
    """Every ending routes through one coordinator that changes no verdict."""

    def test_finalizing_is_reachable_only_through_the_coordinator(self) -> None:
        """Structural, because commit failures and interrupts are hard to stage.

        Every persisted ending — including the ones no fixture here reaches —
        gets audited exactly when finalizing has no other way in.

        Both modules are read, not just the one that owns the terminal path: the
        runner keeping its own way into ``_finish_run`` would reopen the same
        hole the assertion exists to close.
        """
        callers: set[str] = set()
        for module in (run_termination_terminal, runner):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            callers |= {
                node.name
                for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef)
                and any(
                    isinstance(call.func, ast.Attribute)
                    and call.func.attr == "_finish_run"
                    for call in ast.walk(node)
                    if isinstance(call, ast.Call)
                )
            }

        self.assertEqual({"_terminalize_run"}, callers)

    def test_the_exit_code_survives_the_coordinator_unchanged(self) -> None:
        """For an ending the run earned, which is the only kind here.

        The terminal adjudicator is the sole exception, and it is exercised by
        ``test_an_unearned_success_is_refused_before_the_audit_runs``.
        """
        for exit_code in (0, 1, turn_execution_constants.INTERRUPTED_EXIT):
            with (
                self.subTest(exit_code=exit_code),
                tempfile.TemporaryDirectory() as tmp,
            ):
                payload = self._payload(Path(tmp), ["--audit-harness", "claude"])

                code, calls = self._terminalize(
                    payload, outcome="complete", exit_code=exit_code
                )

                self.assertEqual(exit_code, code)
                self.assertEqual(1, len(calls))

    def test_an_unearned_success_is_refused_before_the_audit_runs(self) -> None:
        """Adjudication is the one thing in the coordinator that may overrule.

        It also runs first, so the audit reads the verdict the run actually
        ended on rather than the success it walked in claiming.
        """
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(
                Path(tmp), ["--audit-harness", "claude", "--review-harness", "claude"]
            )

            code, calls = self._terminalize(payload, outcome="complete", exit_code=0)

            self.assertEqual(1, code)
            self.assertFalse(payload["ok"])
            self.assertTrue(payload["paused"])
            self.assertEqual(
                verification_transitions.REVIEW_NOT_CLEAR_REASON,
                payload["pause_reason"],
            )
            self.assertEqual(1, len(calls))
            audited = calls[0]["state_payload"]
            self.assertTrue(audited["paused"])
            self.assertEqual(
                verification_transitions.REVIEW_NOT_CLEAR_REASON,
                audited["pause_reason"],
            )

    def test_the_terminal_event_carries_the_bounded_assurance_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])

            self._terminalize(
                payload,
                outcome="complete",
                exit_code=0,
                summary=_summary("findings", issue_ids=("ASI-1",), new_issue_count=1),
            )

            record = read_jsonl(Path(str(payload["events_path"])))[-1]
            self.assertEqual(events.RUN_FINISHED_EVENT, record["name"])
            assurance = record["payload"]["assurance"]
            self.assertEqual("findings", assurance["state"])
            self.assertEqual(["ASI-1"], assurance["issue_ids"])
            self.assertNotIn("findings", assurance)

    def test_the_terminal_event_carries_the_additive_operator_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])

            self._terminalize(
                payload,
                outcome="complete",
                exit_code=0,
                summary=_summary(
                    "findings",
                    issue_ids=("ASI-1",),
                    new_issue_count=1,
                    artifacts=(
                        assurance_models_findings.EvidenceRef(
                            kind="artifact", locator="run/supervisor-audit.json"
                        ),
                    ),
                ),
            )

            report = read_jsonl(Path(str(payload["events_path"])))[-1]["payload"][
                "assurance_report"
            ]
            self.assertEqual(["ASI-1"], report["issue_ids"])
            self.assertEqual(1, report["new_issue_count"])
            self.assertEqual(0, report["recurring_issue_count"])
            self.assertFalse(report["partial"])
            self.assertEqual(0, report["open_issue_count"])
            self.assertEqual("asl assurance list", report["list_command"])
            self.assertEqual(
                str(Path(str(payload["run_dir"])) / "supervisor-audit.json"),
                report["report_path"],
            )
            self.assertEqual(report, payload["assurance_report"])

    def test_a_partial_verdict_is_reported_as_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])

            self._terminalize(
                payload,
                outcome="complete",
                exit_code=0,
                summary=_summary(
                    "unavailable",
                    reason="timeout",
                    issue_ids=("ASI-1",),
                    new_issue_count=1,
                ),
            )

            self.assertTrue(payload["assurance_report"]["partial"])

    def test_an_unaudited_ending_carries_no_operator_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])

            self._terminalize(payload, outcome="dry-run", exit_code=0)

            self.assertIsNone(payload.get("assurance_report"))
            record = read_jsonl(Path(str(payload["events_path"])))[-1]
            self.assertIsNone(record["payload"]["assurance_report"])

    def test_the_audit_precedes_the_terminal_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])
            event_path = Path(str(payload["events_path"]))
            seen: list[list[str]] = []

            def record(plan: object, **kwargs: object):
                seen.append(
                    [item["name"] for item in read_jsonl(event_path)]
                    if event_path.exists()
                    else []
                )
                return _summary()

            self._stage_outcome(payload, "complete")
            with mock.patch.object(supervisor_audit, "audit_terminal_run", record):
                run_termination._terminalize_run(
                    exit_code=0,
                    event_path=event_path,
                    payload=payload,
                    write_readiness_state=readiness_gate.write_readiness_state,
                    audit_context=self._context(payload),
                )

            self.assertEqual([[events.FINALIZATION_STARTED_EVENT]], seen)
            self.assertEqual(
                [
                    events.FINALIZATION_STARTED_EVENT,
                    events.FINALIZATION_FINISHED_EVENT,
                    events.RUN_FINISHED_EVENT,
                ],
                [item["name"] for item in read_jsonl(event_path)],
            )

    def test_an_unaudited_ending_finalizes_without_launching_an_auditor(self) -> None:
        for outcome in sorted(run_termination._UNAUDITED_TERMINAL_OUTCOMES):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmp:
                payload = self._payload(Path(tmp), ["--audit-harness", "claude"])

                code, calls = self._terminalize(payload, outcome=outcome, exit_code=0)

                self.assertEqual(0, code)
                self.assertEqual([], calls)
                record = read_jsonl(Path(str(payload["events_path"])))[-1]
                self.assertEqual(events.RUN_FINISHED_EVENT, record["name"])

    def test_a_run_without_an_independent_role_is_still_audited(self) -> None:
        """``unavailable`` is a starting point the audit can still improve on."""
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), [])
            self.assertEqual("unavailable", payload["assurance"]["state"])

            code, calls = self._terminalize(payload, outcome="complete", exit_code=0)

            self.assertEqual(0, code)
            self.assertEqual(1, len(calls))
            self.assertEqual("all-clear", payload["assurance"]["state"])

    def test_an_opted_out_run_launches_no_checks_at_all(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--no-supervisor-audit"])

            code, calls = self._terminalize(payload, outcome="complete", exit_code=0)

            self.assertEqual(0, code)
            self.assertEqual([], calls)
            self.assertEqual("skipped", payload["assurance"]["state"])

    def test_a_run_that_already_holds_a_verdict_is_not_audited_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])
            payload["assurance"] = _summary(
                "findings", issue_ids=("ASI-1",), new_issue_count=1
            ).to_dict()

            code, calls = self._terminalize(payload, outcome="complete", exit_code=0)

            self.assertEqual(0, code)
            self.assertEqual([], calls)
            self.assertEqual("findings", payload["assurance"]["state"])

    def test_the_ledger_root_is_kept_apart_from_the_plan_state_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._payload(Path(tmp), ["--audit-harness", "claude"])
            context = self._context(payload)

            _, calls = self._terminalize(payload, outcome="complete", exit_code=0)

            self.assertEqual(context.state_dir, calls[0]["state_dir"])
            self.assertEqual(context.ledger_state_dir, calls[0]["ledger_state_dir"])
            self.assertNotEqual(context.state_dir, calls[0]["ledger_state_dir"])


if __name__ == "__main__":
    unittest.main()
