"""The completion boundary's end commit, review stop and seam ownership."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    commit_settlement,
    plans_errors,
    plans_snapshot,
    review_cycle,
    review_delta,
    review_session_files,
    run_completion,
    run_completion_support,
    run_completion_types,
    run_coordination_control_drain,
    run_termination,
)
from agent_session_loop.run_errors import RunError
from tests.support_asl_run_completion import (
    CompletionTestCase,
)

ASL_TEST_PORTABLE = True


class EndCommitTests(CompletionTestCase):
    """The end-of-run commit is owed once and never ends the run."""

    def setUp(self) -> None:
        super().setUp()
        self.targets = mock.patch.object(
            commit_settlement,
            "_registered_end_commit_targets",
            return_value=(),
        )
        self.targets.start()
        self.addCleanup(self.targets.stop)

    def run_end_commit(self, **group: Any) -> run_completion_types.CompletionOutcome:
        snapshot = self.snapshot(("complete",))
        with mock.patch.object(
            commit_settlement, "_run_commit_group", **group
        ) as commit_group:
            self.commit_group = commit_group
            return self.complete(snapshot, commit_mode="end")

    def test_a_successful_commit_sends_the_loop_round_again(self) -> None:
        outcome = self.run_end_commit(return_value=({"ok": True}, None))

        self.assertEqual(run_completion_types.ACTION_CONTINUE, outcome.action)
        self.assertEqual([], self.soft_fail.calls)
        self.assertTrue(self.ctx.commit_at_end_attempted)
        self.assertEqual(None, self.commit_group.call_args.kwargs["session_id"])

    def test_the_attempt_is_spent_before_the_commit_runs(self) -> None:
        seen: list[bool] = []

        def record(**kwargs: Any) -> tuple[dict[str, Any] | None, None]:
            seen.append(self.ctx.commit_at_end_attempted)
            return (None, None)

        self.run_end_commit(side_effect=record)

        self.assertEqual(
            [True],
            seen,
            "marking the attempt after the commit would let a failure retry "
            "here forever; the retry belongs to the owed-group settlement",
        )

    def test_a_failed_commit_soft_fails_and_keeps_the_run_going(self) -> None:
        outcome = self.run_end_commit(
            return_value=({"status": "failed"}, {"error": "dirty tree"})
        )

        self.assertEqual(run_completion_types.ACTION_CONTINUE, outcome.action)
        (call,) = self.soft_fail.calls
        self.assertEqual("end", call["scope"])
        self.assertIsNone(call["session_id"])
        self.assertEqual({"error": "dirty tree"}, call["commit"])
        self.assertIsNone(call["error"])
        self.assertEqual([], self.ctx.pauses)

    def test_a_raised_commit_error_is_absorbed_rather_than_propagated(self) -> None:
        outcome = self.run_end_commit(side_effect=RunError("no repository"))

        self.assertEqual(run_completion_types.ACTION_CONTINUE, outcome.action)
        (call,) = self.soft_fail.calls
        self.assertEqual("no repository", call["error"])
        self.assertIsNone(call["group"])
        self.assertIsNone(call["commit"])
        self.assertTrue(self.ctx.commit_at_end_attempted)

    def test_the_next_pass_moves_on_to_the_review(self) -> None:
        self.run_end_commit(side_effect=RunError("no repository"))
        self.assertTrue(self.ctx.commit_at_end_attempted)

        snapshot = plans_snapshot.inspect_plan(self.plan_dir)
        with mock.patch.object(commit_settlement, "_run_commit_group") as never:
            outcome = self.complete(snapshot, commit_mode="end")

        never.assert_not_called()
        self.assertEqual(run_completion_types.ACTION_BREAK, outcome.action)
        self.assertEqual("all-complete", self.ctx.payload["reason"])


class StopBeforeReviewTests(CompletionTestCase):
    """A stop queued while the last session ran is seen by the review."""

    def setUp(self) -> None:
        super().setUp()
        self.stopped = mock.patch.object(run_termination, "_stop_before_review_work")
        self.stop_before_review_work = self.stopped.start()
        self.addCleanup(self.stopped.stop)
        self.resume = mock.patch.object(
            review_cycle,
            "_set_review_resume",
            return_value=mock.Mock(action="review"),
        )
        self.set_review_resume = self.resume.start()
        self.addCleanup(self.resume.stop)

    def drain_that_queues_a_stop(self, **kwargs: Any) -> None:
        """Stand in for the queue drain, delivering a stop the way it would."""
        self.run_controls.state.request_stop_after_current()
        self.drained_before_resume = not self.set_review_resume.called

    def test_the_queue_is_drained_before_the_stop_flag_is_read(self) -> None:
        snapshot = self.snapshot(("complete",))

        with mock.patch.object(
            run_coordination_control_drain,
            "drain_external_control_queue",
            side_effect=self.drain_that_queues_a_stop,
        ):
            outcome = self.complete(snapshot, review_requested=True)

        self.assertTrue(
            self.drained_before_resume,
            "the drain must run before the review resume is computed",
        )
        self.stop_before_review_work.assert_called_once()
        self.assertEqual(run_completion_types.ACTION_BREAK, outcome.action)
        self.assertFalse(
            self.ctx.review_appended,
            "a stop observed before the review means no review session is "
            "appended, so a later resume still owes one",
        )

    def test_no_stop_leaves_the_review_to_proceed(self) -> None:
        snapshot = self.snapshot(("complete",))

        # A single-repository run: no workspace, and the delta context is the
        # git-touching collaborator this boundary is not the test subject of.
        self.ctx.verification_context = mock.Mock(workspace=None)

        with (
            mock.patch.object(
                run_coordination_control_drain,
                "drain_external_control_queue",
            ),
            mock.patch.object(
                review_delta,
                "_compute_review_delta_context",
                return_value=(None, None),
            ),
            mock.patch.object(
                review_session_files,
                "ensure_generated_review_session",
                side_effect=plans_errors.PlanError("cannot write"),
            ),
        ):
            outcome = self.complete(snapshot, review_requested=True)

        self.stop_before_review_work.assert_not_called()
        self.assertEqual(run_completion_types.ACTION_BREAK, outcome.action)
        (pause,) = self.ctx.pauses
        self.assertEqual("malformed-plan", pause["reason"])


class SeamOwnershipTests(unittest.TestCase):
    """The collaborators the boundary names are the ones it actually needs."""

    def test_the_context_protocol_is_structural(self) -> None:
        self.assertTrue(
            issubclass(run_completion_types.RunContext, object)
            and getattr(run_completion_types.RunContext, "_is_protocol", False),
            "RunContext must stay a Protocol: importing the runner's "
            "dataclass is the dependency this extraction removed",
        )

    def test_the_modules_the_boundary_reaches_are_all_extracted(self) -> None:
        def imported(module: Any) -> set[str]:
            source = Path(module.__file__).read_text(encoding="utf-8")
            return {
                alias.name
                for node in ast.parse(source).body
                if isinstance(node, ast.ImportFrom) and node.module is None
                for alias in node.names
            }

        self.assertIn("run_coordination_control_drain", imported(run_completion))
        self.assertIn("run_termination", imported(run_completion_support))
        for module in (run_completion, run_completion_support):
            self.assertNotIn("runner", imported(module))


if __name__ == "__main__":
    unittest.main()
