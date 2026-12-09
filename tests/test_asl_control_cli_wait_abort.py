"""ControlCliWaitAbortTests: `asl control abort --wait`."""

from __future__ import annotations

from unittest import mock

from agent_session_loop import (
    control_cli,
    control_cli_enqueue,
    control_cli_wait,
    events,
    harnesses,
)
from tests.support_asl_control_cli_wait import ControlCliWaitCase


class ControlCliWaitAbortTests(ControlCliWaitCase):
    """`asl control abort --wait`: terminal actions and timeout reasons."""

    def test_abort_wait_blocks_until_the_degraded_abort_finishes_the_run(
        self,
    ) -> None:
        # No abort signal is armed, so the drain degrades the abort to
        # stop-after-current immediately — the terminal action the CLI is
        # waiting for, recorded as degraded because nothing was killed. The
        # wait ends on the run finishing, not on that action: the run still
        # finalizes, holding the lock.
        self.mark_run_active()

        with self.background_runner(after_drain=self.append_run_finished):
            exit_code, payload = self.payload_from(
                control_cli.control_abort_from_args,
                self.args(
                    wait=True,
                    wait_timeout=10.0,
                    grace_seconds=None,
                    reason=None,
                ),
            )

        self.assertEqual(0, exit_code, payload)
        self.assertTrue(payload["wait"]["observed"])
        self.assertTrue(payload["wait"]["run_finished"])
        self.assertEqual(
            events.RUN_CONTROL_ACTION_ABORT_TURN_DEGRADED,
            payload["wait"]["terminal_action"],
        )

    def test_abort_wait_blocks_until_a_worker_satisfies_the_turn(self) -> None:
        self.mark_run_active()
        abort = harnesses.AbortSignal()

        def satisfied_by_worker() -> None:
            # Stands in for the worker that stopped on its own inside the grace
            # window; only the runner records this action.
            events.append_event(
                self.event_path,
                events.Event(
                    events.RUN_CONTROL_EVENT,
                    {
                        "run_id": "20260724T100000Z-1",
                        "action": (
                            events.RUN_CONTROL_ACTION_ABORT_TURN_SATISFIED_BY_WORKER
                        ),
                        "message": "abort satisfied by worker",
                    },
                ),
            )
            self.append_run_finished()

        with self.background_runner(abort=abort, after_drain=satisfied_by_worker):
            exit_code, payload = self.payload_from(
                control_cli.control_abort_from_args,
                self.args(
                    wait=True,
                    wait_timeout=10.0,
                    grace_seconds=None,
                    reason=None,
                ),
            )

        self.assertEqual(0, exit_code, payload)
        self.assertTrue(payload["wait"]["run_finished"])
        self.assertEqual(
            events.RUN_CONTROL_ACTION_ABORT_TURN_SATISFIED_BY_WORKER,
            payload["wait"]["terminal_action"],
        )

    def test_abort_wait_fails_when_a_timeout_preempts_the_abort(self) -> None:
        self.mark_run_active()
        abort = harnesses.AbortSignal()

        def preempted() -> None:
            # Stands in for the turn timeout (or an interrupt) ending the turn
            # inside the grace window: neither the worker nor the abort did.
            events.append_event(
                self.event_path,
                events.Event(
                    events.RUN_CONTROL_EVENT,
                    {
                        "run_id": "20260724T100000Z-1",
                        "action": events.RUN_CONTROL_ACTION_ABORT_TURN_PREEMPTED,
                        "message": "turn abort preempted by the turn timeout",
                    },
                ),
            )
            self.append_run_finished()

        with self.background_runner(abort=abort, after_drain=preempted):
            exit_code, payload = self.payload_from(
                control_cli.control_abort_from_args,
                self.args(
                    wait=True,
                    wait_timeout=10.0,
                    grace_seconds=None,
                    reason=None,
                ),
            )

        # An outcome arrived, but not the one asked for: claiming success here
        # is the false compliance `--wait` exists to rule out.
        self.assertEqual(1, exit_code, payload)
        self.assertEqual(
            events.RUN_CONTROL_ACTION_ABORT_TURN_PREEMPTED, payload["reason"]
        )
        self.assertIn("did not take effect", payload["error"])
        self.assertIn("turn abort preempted", payload["error"])
        self.assertEqual(
            events.RUN_CONTROL_ACTION_ABORT_TURN_PREEMPTED,
            payload["details"]["wait"]["terminal_action"],
        )
        self.assertTrue(payload["details"]["wait"]["run_finished"])

    def test_abort_wait_timeout_after_delivery_reports_abort_timeout(self) -> None:
        self.mark_run_active()
        real_wait = control_cli_wait._wait_for_receipt

        def receipt_without_outcome(plan_dir, **kwargs):
            # Emulate a runner that acknowledged the command but whose grace
            # window outlasts the wait: append only the receipt, then let the
            # real tail run against a zero-length deadline.
            events.append_event(
                self.event_path,
                events.Event(
                    events.RUN_CONTROL_EVENT,
                    {
                        "run_id": "20260724T100000Z-1",
                        "action": events.RUN_CONTROL_ACTION_COMMAND_OBSERVED,
                        "command_id": kwargs["command_id"],
                        "message": "control command observed",
                    },
                ),
            )
            return real_wait(plan_dir, **kwargs)

        with mock.patch.object(
            control_cli_enqueue, "_wait_for_receipt", receipt_without_outcome
        ):
            exit_code, payload = self.payload_from(
                control_cli.control_abort_from_args,
                self.args(
                    wait=True,
                    wait_timeout=0.0,
                    grace_seconds=None,
                    reason=None,
                ),
            )

        self.assertEqual(1, exit_code)
        self.assertEqual("abort-timeout", payload["reason"])
        self.assertTrue(payload["details"]["wait"]["observed"])
        self.assertIsNone(payload["details"]["wait"]["terminal_action"])

    def test_abort_wait_timeout_while_finalizing_says_the_run_is_finalizing(
        self,
    ) -> None:
        # The turn ended and the abort was honored, but the run is still
        # auditing itself and holds the lock: reporting success here is what
        # taught a supervisor to read a finalizing run as a hang.
        self.mark_run_active()
        self.mark_run_finalizing()
        real_wait = control_cli_wait._wait_for_receipt

        def receipt_then_honored(plan_dir, **kwargs):
            for action in (
                events.RUN_CONTROL_ACTION_COMMAND_OBSERVED,
                events.RUN_CONTROL_ACTION_ABORT_TURN_HONORED,
            ):
                events.append_event(
                    self.event_path,
                    events.Event(
                        events.RUN_CONTROL_EVENT,
                        {
                            "run_id": "20260724T100000Z-1",
                            "action": action,
                            "command_id": kwargs["command_id"],
                            "message": "abort turn honored",
                        },
                    ),
                )
            return real_wait(plan_dir, **kwargs)

        with mock.patch.object(
            control_cli_enqueue, "_wait_for_receipt", receipt_then_honored
        ):
            exit_code, payload = self.payload_from(
                control_cli.control_abort_from_args,
                self.args(
                    wait=True,
                    wait_timeout=0.0,
                    grace_seconds=None,
                    reason=None,
                ),
            )

        self.assertEqual(1, exit_code)
        self.assertEqual("finalization-timeout", payload["reason"])
        wait = payload["details"]["wait"]
        self.assertTrue(wait["observed"])
        self.assertEqual(
            events.RUN_CONTROL_ACTION_ABORT_TURN_HONORED, wait["terminal_action"]
        )
        self.assertFalse(wait["run_finished"])
        self.assertEqual("assurance-audit", wait["finalizing"]["phase"])
        self.assertTrue(wait["finalizing"]["cancellable"])
        self.assertIn("repeat `asl control abort`", wait["note"])
