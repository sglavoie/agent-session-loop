"""One turn's correction, and the attempt that carries it.

``redirect_continuation`` joins two halves that session 9 and session 10 built
without either of them knowing what a *run* does afterwards, so these tests are
about the join rather than about either half: which of a settlement and an
acceptance wins when they race, what survives the turn that was interrupted,
and what the next attempt is allowed to do with it.

The claims, in the order the module argues them:

* the latch is one-sided both ways -- an acceptance that landed first denies its
  turn a completion, and a settlement that landed first refuses every later
  correction *without* settling it in the journal, so the request expires on the
  deadline its producer was told about;
* what survives is a handle and never the words: operation ids, digests, the
  conversation and the attempt lineage, with the feedback left behind the
  journal's single reader;
* the disposition is decided from the acceptance rather than from the harness
  result, which is what makes a worker killed mid-turn and one that exited
  cleanly a millisecond later the same outcome -- and what keeps an operator's
  own Ctrl-C ahead of both;
* the branch continues the same session, hands back a plan image with the
  completion claim withdrawn, pauses rather than starting a successor beside a
  predecessor that could not be shown gone, and gives way to a stop or an abort
  queued after the correction;
* a harness switch queued for the next session does not quietly take the
  conversation the correction was written against: it is deferred and recorded;
* and, end to end through the run loop with a fake worker: the corrected
  session is attempted again on the conversation it was corrected on, told
  which operations were interrupted, without the plan advancing, without a
  failure budget being spent, and without a commit;
* and, when that next attempt never launches -- its conversation could not be
  confirmed, so the run pauses between assembling the prompt and spawning a
  worker -- the correction is handed back rather than counted as delivered, and
  the authorized fresh start that follows is the one that says it.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any
from unittest import mock

from agent_session_loop import (
    clock,
    redirect_continuation,
    redirect_continuation_models,
    redirect_control,
    redirect_store_models,
    redirect_store_requests,
    redirect_store_vocab,
)

from .asl_redirect_continuation_support import (
    FEEDBACK,
    WORKER_PID,
    FakeController,
    JournalTestCase,
    target,
    termination_report,
)
from .asl_redirect_control_support import _FakeCancellation, _Tools

ASL_TEST_PORTABLE = True


class SerializationTests(JournalTestCase):
    """Completion and acceptance contend for one latch, and only one wins."""

    def test_a_correction_that_beat_the_settlement_denies_the_completion(self) -> None:
        request = self.submit()
        turn_redirect, controller = self.gate()
        turn_redirect.bind_worker(WORKER_PID)

        accepted = turn_redirect.accept(request)

        assert accepted is not None
        self.assertEqual("op-1", accepted.operation_id)
        self.assertEqual(["op-1"], controller.accepted)
        self.assertTrue(turn_redirect.redirected)
        # The settlement still happens -- the turn did end -- but it reports
        # that it did not close a clean turn, which is the completion claim
        # being taken away rather than a second chance to make one.
        self.assertFalse(turn_redirect.settle())
        self.assertEqual(
            redirect_store_vocab.STATE_ACCEPTED, self.journal().request("op-1").state
        )

    def test_a_settled_turn_refuses_a_late_correction_without_settling_it(self) -> None:
        request = self.submit()
        turn_redirect, controller = self.gate()
        turn_redirect.bind_worker(WORKER_PID)

        self.assertTrue(turn_redirect.settle())
        self.assertIsNone(turn_redirect.accept(request))

        self.assertFalse(turn_redirect.redirected)
        self.assertEqual([], controller.accepted)
        payload = turn_redirect.to_payload()
        self.assertEqual(
            [
                {
                    "operation_id": "op-1",
                    "reason": redirect_continuation_models.REFUSE_TURN_SETTLED,
                }
            ],
            payload["refused"],
        )
        # Refused by this turn, not answered by the run: the request is still
        # pending, so it expires on its producer's deadline and stays visible
        # to the operator who sent it.
        pending = self.journal().pending()
        self.assertEqual(("op-1",), tuple(item.operation_id for item in pending))
        self.assertEqual(redirect_store_vocab.STATE_SUBMITTED, pending[0].state)

    def test_the_settlement_waits_for_an_acceptance_already_appending(self) -> None:
        """The latch is held across the journal append, not around it."""
        request = self.submit()
        controller = FakeController(report=termination_report())
        controller.gate.clear()
        turn_redirect, _ = self.gate(controller=controller)
        turn_redirect.bind_worker(WORKER_PID)
        outcome: list[Any] = []

        accepting = threading.Thread(
            target=lambda: outcome.append(turn_redirect.accept(request))
        )
        accepting.start()
        try:
            self.assertTrue(controller.entered.wait(10.0))
            settled: list[bool] = []
            settling = threading.Thread(
                target=lambda: settled.append(turn_redirect.settle())
            )
            settling.start()
            # The settlement cannot land while the append is in flight: it is
            # still running a second later, and releasing the append is what
            # lets it finish -- reporting, then, that the turn was not clean.
            settling.join(0.2)
            self.assertTrue(settling.is_alive())
            self.assertEqual([], settled)
            controller.gate.set()
            settling.join(10.0)
            self.assertEqual([False], settled)
        finally:
            controller.gate.set()
            accepting.join(10.0)
        self.assertIsNotNone(outcome[0])
        self.assertTrue(turn_redirect.redirected)

    def test_settling_twice_reports_the_first_answer(self) -> None:
        turn_redirect, _ = self.gate()
        turn_redirect.bind_worker(WORKER_PID)

        self.assertTrue(turn_redirect.settle())
        self.assertTrue(turn_redirect.settle())

    def test_a_respawned_worker_rebinds_until_a_correction_arms(self) -> None:
        # Codex's app-server fallback spawns `codex exec` through the same
        # callback once the first process has exited.
        workers: list[int] = []
        controllers: list[FakeController] = []

        def build(worker: Any) -> FakeController:
            workers.append(worker.pid)
            controllers.append(FakeController(report=termination_report()))
            return controllers[-1]

        turn_redirect = redirect_continuation.TurnRedirect(
            plan_dir=self.plan_dir,
            target=target(1),
            state_dir=self.state_dir,
            build_controller=build,
            poll_seconds=0.01,
            bind_wait_seconds=0.05,
            report_wait_seconds=0.5,
        )
        self.addCleanup(turn_redirect.close)

        turn_redirect.bind_worker(WORKER_PID)
        turn_redirect.bind_worker(WORKER_PID + 1)
        self.assertIsNotNone(turn_redirect.accept(self.submit()))
        turn_redirect.bind_worker(WORKER_PID + 2)

        self.assertEqual([WORKER_PID, WORKER_PID + 1], workers)
        self.assertEqual(1, controllers[0].released)
        self.assertEqual([], controllers[0].accepted)
        self.assertEqual(["op-1"], controllers[1].accepted)

    def test_a_correction_with_no_worker_to_stop_is_refused(self) -> None:
        request = self.submit()
        turn_redirect, controller = self.gate()

        self.assertIsNone(turn_redirect.accept(request))

        self.assertEqual([], controller.accepted)
        self.assertEqual(
            [
                {
                    "operation_id": "op-1",
                    "reason": redirect_continuation_models.REFUSE_WORKER_UNBOUND,
                }
            ],
            turn_redirect.to_payload()["refused"],
        )
        self.assertEqual(
            redirect_store_vocab.STATE_SUBMITTED, self.journal().request("op-1").state
        )

    def test_an_unreadable_channel_is_refused_rather_than_swallowed(self) -> None:
        turn_redirect = redirect_continuation.TurnRedirect(
            plan_dir=self.plan_dir,
            target=target(),
            state_dir=self.state_dir,
            read_pending=mock.Mock(side_effect=OSError("journal is gone")),
            build_controller=lambda _worker: FakeController(),
            poll_seconds=0.01,
            bind_wait_seconds=0.05,
            report_wait_seconds=0.1,
        )
        self.addCleanup(turn_redirect.close)

        turn_redirect._drain()

        self.assertEqual(
            [
                {
                    "operation_id": None,
                    "reason": redirect_continuation_models.REFUSE_CHANNEL_UNREADABLE,
                }
            ],
            turn_redirect.to_payload()["refused"],
        )
        self.assertFalse(turn_redirect.redirected)

    def test_a_store_refusal_is_recorded_under_the_store_s_own_reason(self) -> None:
        request = self.submit()
        controller = FakeController()
        controller.accept = mock.Mock(  # type: ignore[method-assign]
            side_effect=redirect_store_models.RedirectStoreError(
                redirect_store_vocab.ERROR_REQUEST_EXPIRED, "too late"
            )
        )
        turn_redirect, _ = self.gate(controller=controller)
        turn_redirect.bind_worker(WORKER_PID)

        self.assertIsNone(turn_redirect.accept(request))

        self.assertEqual(
            [
                {
                    "operation_id": "op-1",
                    "reason": redirect_store_vocab.ERROR_REQUEST_EXPIRED,
                }
            ],
            turn_redirect.to_payload()["refused"],
        )

    def test_a_refused_correction_leaves_the_next_one_a_live_channel(self) -> None:
        """The gate keeps one controller per turn, so a refusal may not spend it.

        Driven against the real
        :class:`~agent_session_loop.redirect_control.UrgentController` rather
        than :class:`FakeController`, because this is exactly the seam a
        stand-in cannot hold: a fake would record both ``accept`` calls and
        report the second correction accepted while nothing at all counted down
        behind the journal record.
        """
        expired = redirect_store_requests.submit_request(
            self.plan_dir,
            target=target(),
            feedback=FEEDBACK,
            state_dir=self.state_dir,
            operation_id="op-expired",
            ttl_seconds=1,
            now=clock.utc_now() - timedelta(seconds=2),
        )
        valid = self.submit("op-valid")
        tools = _Tools()
        cancellation = _FakeCancellation()
        controllers: list[redirect_control.UrgentController] = []

        def build(worker):
            controller = redirect_control.UrgentController(
                worker=worker,
                cancellation=cancellation,
                tools=tools.bundle(),
                window_seconds=0.02,
                collection_wait_seconds=0.0,
                environ={},
            )
            controllers.append(controller)
            # LIFO: the join is registered first so it runs after the release.
            self.addCleanup(controller.join, 10.0)
            self.addCleanup(controller.release)
            return controller

        turn_redirect = redirect_continuation.TurnRedirect(
            plan_dir=self.plan_dir,
            target=target(),
            state_dir=self.state_dir,
            build_controller=build,
            poll_seconds=0.01,
            bind_wait_seconds=0.5,
            report_wait_seconds=1.0,
        )
        self.addCleanup(turn_redirect.close)
        turn_redirect.bind_worker(WORKER_PID)

        self.assertIsNone(turn_redirect.accept(expired))
        accepted = turn_redirect.accept(valid)

        self.assertIsNotNone(accepted)
        self.assertEqual("op-valid", accepted.operation_id)
        self.assertEqual(
            redirect_store_vocab.STATE_ACCEPTED,
            self.journal().request("op-valid").state,
        )
        self.assertEqual(1, len(cancellation.armed))
        self.assertTrue(controllers[0].wait_escalated(10.0))
        self.assertEqual([WORKER_PID], tools.force_stopped)
        self.assertEqual(
            redirect_store_vocab.ERROR_REQUEST_EXPIRED,
            turn_redirect.to_payload()["refused"][0]["reason"],
        )
