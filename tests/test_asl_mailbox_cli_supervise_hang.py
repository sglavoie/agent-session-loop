"""``asl outbox supervise`` reports a suspected hang while the run goes on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest import mock

from agent_session_loop import (
    hang_report,
    mailbox_appenders,
    mailbox_cli_constants,
    mailbox_cli_outbox,
    mailbox_cursors,
    mailbox_validation,
    supervision_liveness,
)
from tests.asl_control_mailbox_cli_support import MailboxCliTestsBase


def _ago(seconds: float) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()


class SuperviseHangTests(MailboxCliTestsBase):
    def setUp(self) -> None:
        super().setUp()
        self.launch = mailbox_validation.new_supervision_id()
        self.write_liveness_record(self.launch)
        alive = mock.patch.object(
            supervision_liveness, "probe", return_value=supervision_liveness.ALIVE
        )
        alive.start()
        self.addCleanup(alive.stop)

    def _hang(self, *, since: str, **fields: Any) -> None:
        self.write_active_turn(
            idle_seconds=300,
            hang_suspected={
                "reason": hang_report.HANG_REASON_RESULT_RECEIVED,
                "detected_at": since,
            },
            **fields,
        )

    def _supervise(self) -> list[str]:
        code, lines = self.supervise_lines(supervision_id=self.launch)
        self.assertEqual(0, code)
        return lines

    def test_a_hang_is_reported_once_with_the_workers_own_explanation(self) -> None:
        self._hang(since=_ago(120))
        mailbox_appenders.append_notice(
            self.plan_dir,
            "`just accept` is running; it takes 2 to 3 hours.",
            run_id="run-live",
            session_id="5",
            turn_index=2,
            state_dir=self.state_dir,
        )

        lines = self._supervise()

        self.assertEqual("ACTION hang=5", lines[0])
        text = "\n".join(lines)
        self.assertIn("its reply ended but a process it started is still", text)
        self.assertIn("it takes 2 to 3 hours.", text)
        self.assertIn("reissue the identical command", text)
        self.assertEqual(["IDLE"], self._supervise())

    def test_a_hang_that_stays_is_reported_again(self) -> None:
        self._hang(since=_ago(7200))
        self.assertEqual("ACTION hang=5", self._supervise()[0])
        reported = mailbox_cursors.read_supervision_hang_reported(
            self.plan_dir, self.launch, state_dir=self.state_dir
        )
        assert reported is not None
        mailbox_cursors.write_supervision_cursor(
            self.plan_dir,
            self.launch,
            0,
            state_dir=self.state_dir,
            hang_reported=(
                reported[0],
                reported[1] - timedelta(seconds=hang_report.REPEAT_REPORT_SECONDS),
            ),
        )
        self.assertEqual("ACTION hang=5", self._supervise()[0])

    def test_a_new_hang_is_reported_even_right_after_another(self) -> None:
        self._hang(since=_ago(600))
        self.assertEqual("ACTION hang=5", self._supervise()[0])
        self._hang(since=_ago(90))
        self.assertEqual("ACTION hang=5", self._supervise()[0])

    def test_only_firm_evidence_is_reported(self) -> None:
        zero_cpu = {
            "reason": hang_report.HANG_REASON_ZERO_CPU,
            "detected_at": _ago(3000),
        }
        cases: tuple[tuple[str, dict[str, Any], str], ...] = (
            ("quiet, CPU unknown", {"idle_seconds": 901}, "ACTION hang=5"),
            (
                "quiet, no CPU",
                {"idle_seconds": 901, "hang_suspected": zero_cpu},
                "ACTION hang=5",
            ),
            (
                "quiet but working",
                {"idle_seconds": 5000, "hang_cpu_progress": {"progressing": True}},
                "IDLE",
            ),
            (
                "not quiet for long",
                {"idle_seconds": 600, "hang_suspected": zero_cpu},
                "IDLE",
            ),
            (
                "waiting for a reply",
                {"idle_seconds": 5000, "input_wait_active": True},
                "IDLE",
            ),
        )
        for name, fields, expected in cases:
            with self.subTest(case=name):
                self.launch = mailbox_validation.new_supervision_id()
                self.write_liveness_record(self.launch)
                self.write_active_turn(last_activity_at=_ago(5000), **fields)
                self.assertEqual(expected, self._supervise()[0])

        with self.subTest(case="reply ended moments ago"):
            self._hang(since=_ago(5))
            self.assertEqual(["IDLE"], self._supervise())

    def test_a_dead_runners_last_turn_is_not_a_hang(self) -> None:
        self._hang(since=_ago(7200))
        with mock.patch(
            "agent_session_loop.state_abandonment._live_run_id", return_value=None
        ):
            self.assertEqual(["IDLE"], self._supervise())

    def test_a_new_question_then_the_hang_then_the_question_again(self) -> None:
        self._hang(since=_ago(7200))
        mailbox_appenders.append_question(
            self.plan_dir,
            "which API?",
            run_id="run-live",
            session_id="5",
            turn_index=2,
            state_dir=self.state_dir,
        )
        self.assertEqual("ACTION questions=1", self._supervise()[0])
        # Repeating the question at once instead would never let the hang out.
        self.assertEqual("ACTION hang=5", self._supervise()[0])
        with mock.patch.object(
            mailbox_cli_constants, "SUPERVISE_CARRIED_QUESTION_DELAY_SECONDS", 0
        ):
            self.assertEqual("ACTION questions=1", self._supervise()[0])

    def test_json_names_the_hang_and_is_not_a_timeout(self) -> None:
        self._hang(since=_ago(120))
        _code, payload = self.payload_from(
            mailbox_cli_outbox.outbox_supervise_from_args,
            self.args(timeout=0, supervision_id=self.launch),
        )
        self.assertEqual("ACTION", payload["state"])
        self.assertFalse(payload["timed_out"])
        self.assertEqual([], payload["questions"])
        self.assertEqual("5", payload["hang"]["session_id"])
        self.assertEqual(
            hang_report.HANG_REASON_RESULT_RECEIVED, payload["hang"]["reason"]
        )
