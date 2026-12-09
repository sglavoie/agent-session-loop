"""The completion boundary, exercised without the run loop.

``run_completion`` owns the one pass a run takes when selection finds nothing
left to do, and the decision it makes there is ordered: is the plan
inconsistent, does it still owe a commit, does it still owe a review and the
repair children a review can reopen, or is it simply finished. These tests
drive that decision through a stand-in run context defined here rather than
through ``runner``, which is the point of the boundary.

What is covered is the ordering and the once-ness the module docstring
claims, as properties rather than as a walk through one happy path:

* an end commit marks itself attempted before it runs, so a failure spends
  the attempt instead of retrying here;
* a failed end commit soft-fails and still hands the loop "go round again";
* the external control queue is drained *before* ``stop_after_current`` is
  read, so a stop queued while the last session ran is seen by the review;
* every exit from :func:`run_completion.complete_plan` (and the sibling
  ``run_completion_*`` branches it delegates to) states an outcome, so
  the ``break``/``continue`` it replaced cannot come back as a fall-through;
* the runner's branch does nothing but delegate and act on the outcome.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

from agent_session_loop import (
    plans_payloads,
    run_completion,
    run_completion_commit,
    run_completion_repairs,
    run_completion_review,
    run_completion_support,
    run_completion_types,
)
from tests import support_asl_run_loop_view as run_loop_view
from tests.support_asl_run_completion import (
    CompletionTestCase,
)

from .support import assert_no_runner_import

ASL_TEST_PORTABLE = True


class CompletionBoundaryTests(unittest.TestCase):
    """The boundary's own shape, independent of any plan it completes."""

    def complete_plan_node(self) -> ast.FunctionDef:
        source = Path(run_completion.__file__).read_text(encoding="utf-8")
        (node,) = [
            item
            for item in ast.parse(source).body
            if isinstance(item, ast.FunctionDef) and item.name == "complete_plan"
        ]
        return node

    def test_run_completion_does_not_import_the_runner(self) -> None:
        assert_no_runner_import(self, run_completion)

    def test_every_exit_states_an_outcome(self) -> None:
        sibling_modules = (
            run_completion_commit,
            run_completion_repairs,
            run_completion_review,
            run_completion_support,
        )
        trees = [
            (module.__name__, ast.parse(Path(module.__file__).read_text("utf-8")))
            for module in sibling_modules
        ]
        trees.append(
            (
                "run_completion",
                ast.parse(Path(run_completion.__file__).read_text("utf-8")),
            )
        )
        returns: list[tuple[str, ast.Return]] = []
        for name, tree in trees:
            for function in ast.walk(tree):
                if not isinstance(function, ast.FunctionDef):
                    continue
                if name == "run_completion" and function.name != "complete_plan":
                    continue
                returns.extend(
                    (name, statement)
                    for statement in ast.walk(function)
                    if isinstance(statement, ast.Return) and statement.value is not None
                )
        self.assertTrue(returns)
        for name, statement in returns:
            where = f"{name}.py:{statement.lineno}"
            self.assertIsInstance(
                statement.value,
                ast.Call,
                "a bare `return` leaves the caller with no plan image and no "
                "next move, which is the fall-through the moved `break` and "
                f"`continue` could not have ({where})",
            )
            call = statement.value
            assert isinstance(call, ast.Call)
            if isinstance(call.func, ast.Name):
                # A delegation to another function checked by this same test.
                continue
            self.assertEqual(
                "CompletionOutcome",
                getattr(getattr(call.func, "value", None), "id", None),
                "every exit must be built through CompletionOutcome, so the "
                f"action and the snapshot are stated together ({where})",
            )
            self.assertIn(
                getattr(call.func, "attr", None),
                {"again", "stop"},
                f"unknown outcome constructor ({where})",
            )

    def test_the_pass_never_falls_off_its_end(self) -> None:
        node = self.complete_plan_node()
        self.assertIsInstance(
            node.body[-1],
            ast.Return,
            "the branch this replaced ended in `break`, so a pass that fell "
            "off the end would return None and crash the loop's `.snapshot`",
        )

    def test_the_pass_carries_no_loop_statements(self) -> None:
        node = self.complete_plan_node()
        stray = [
            statement
            for statement in ast.walk(node)
            if isinstance(statement, ast.Break | ast.Continue)
        ]
        self.assertEqual(
            [],
            [f"line {statement.lineno}" for statement in stray],
            "the loop's `break` and `continue` are the outcome now; a "
            "surviving one would belong to a loop this module does not own",
        )

    def test_the_two_actions_are_the_two_the_loop_had(self) -> None:
        self.assertEqual("continue", run_completion_types.ACTION_CONTINUE)
        self.assertEqual("break", run_completion_types.ACTION_BREAK)


class RunLoopDelegationTests(unittest.TestCase):
    """The loop's no-pending branch is a delegation and nothing else."""

    def branch(self) -> ast.If:
        source = run_loop_view.assembled_source()
        branches = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name)
            and node.test.left.id == "pending_session"
            and any(isinstance(op, ast.Is) for op in node.test.ops)
        ]
        self.assertEqual(1, len(branches), "expected exactly one no-pending branch")
        return branches[0]

    def test_the_branch_calls_only_the_completion_boundary(self) -> None:
        calls = [
            ast.unparse(node.func)
            for node in ast.walk(self.branch())
            if isinstance(node, ast.Call)
        ]
        self.assertEqual(
            ["run_completion.complete_plan", "functools.partial"],
            calls,
            "the end-of-run commit, the review append, and the repair reopen "
            "belong to run_completion now; a second call here is work that "
            "escaped the boundary",
        )

    def test_the_branch_acts_on_the_outcome_it_is_handed(self) -> None:
        body = self.branch().body
        self.assertIsInstance(body[-1], ast.Break)
        self.assertTrue(
            any(
                isinstance(node, ast.Continue)
                for statement in body
                for node in ast.walk(statement)
            ),
            "a completion pass that grew the plan must send the loop round "
            "again; without the `continue` a review would never be run",
        )
        self.assertTrue(
            any(
                isinstance(node, ast.Attribute) and node.attr == "snapshot"
                for statement in body
                for node in ast.walk(statement)
            ),
            "the loop must adopt the outcome's snapshot, otherwise the next "
            "selection runs against the image the pass started from",
        )


class PlanConsistencyTests(CompletionTestCase):
    """Selection and status disagreeing is a pause, not an ending."""

    def test_a_plan_with_an_unfinished_session_pauses(self) -> None:
        snapshot = self.snapshot(("complete", "blocked"))

        outcome = self.complete(snapshot)

        self.assertEqual(run_completion_types.ACTION_BREAK, outcome.action)
        self.assertIs(snapshot, outcome.snapshot)
        (pause,) = self.ctx.pauses
        self.assertEqual("no-pending-but-incomplete", pause["reason"])
        self.assertIn("snapshot", pause["details"])
        self.assertEqual([snapshot], self.ctx.final_snapshots)

    def test_the_inconsistency_check_runs_before_any_other_obligation(self) -> None:
        snapshot = self.snapshot(("complete", "blocked"))

        outcome = self.complete(
            snapshot,
            commit_mode="end",
            review_requested=True,
        )

        self.assertEqual(run_completion_types.ACTION_BREAK, outcome.action)
        self.assertEqual("no-pending-but-incomplete", self.ctx.pauses[0]["reason"])
        self.assertFalse(
            self.ctx.commit_at_end_attempted,
            "an inconsistent plan must not spend the end-of-run commit: "
            "nothing below the consistency check is meaningful on it",
        )
        self.assertFalse(self.ctx.review_appended)


class AllCompleteTests(CompletionTestCase):
    """A plan that owes nothing ends, and says so in the run's own record."""

    def test_a_finished_plan_stops_with_all_complete(self) -> None:
        snapshot = self.snapshot(("complete", "complete"))

        outcome = self.complete(snapshot)

        self.assertEqual(run_completion_types.ACTION_BREAK, outcome.action)
        self.assertIs(snapshot, outcome.snapshot)
        self.assertEqual("all-complete", self.ctx.payload["reason"])
        self.assertEqual(
            plans_payloads.snapshot_payload(snapshot),
            self.ctx.payload["final_snapshot"],
        )
        self.assertEqual([], self.ctx.pauses)

    def test_a_spent_commit_and_a_spent_review_fall_through_to_the_end(self) -> None:
        snapshot = self.snapshot(("complete",))
        self.ctx.commit_at_end_attempted = True
        self.ctx.review_appended = True

        outcome = self.complete(
            snapshot,
            commit_mode="end",
            review_requested=True,
        )

        self.assertEqual(run_completion_types.ACTION_BREAK, outcome.action)
        self.assertEqual("all-complete", self.ctx.payload["reason"])
        self.assertEqual([], self.soft_fail.calls)
