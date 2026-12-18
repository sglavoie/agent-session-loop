"""Commit observability projected from recorded run history."""

from __future__ import annotations

import copy
import json
import tempfile
from typing import Any

from agent_session_loop import (
    state,
    supervisor_audit_checks,
    supervisor_audit_evidence_constants,
)
from agent_session_loop.assurance_models_findings import DeterministicResult
from tests.support_asl_supervisor_audit_commit_observability import (
    CommitObservabilityCase,
)


class CommitObservabilityTests(CommitObservabilityCase):
    """A commit the guard saw is projected even when the runner made none."""

    def test_a_worker_commit_under_a_null_commit_mode_is_projected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._worker_committed(tmp)

            commits = self._bundle(history).payload["commits"]

            self.assertIsNone(commits["commit_mode"])
            observed = commits["observed_head_transitions"]
            self.assertEqual(1, len(observed))
            self.assertEqual("app", observed[0]["repository"])
            self.assertEqual("turn-0001-01", observed[0]["turn"])
            transition = observed[0]["transition"]
            self.assertEqual("fast-forward", transition["relation"])
            self.assertEqual(1, transition["commits_added"])
            self.assertEqual(self.HEAD_BEFORE, transition["before"])
            self.assertEqual(self.HEAD_AFTER, transition["after"])

            # The move the guard saw is what landed, so the projections a
            # reader reaches for first no longer contradict it.
            self.assertEqual(1, len(commits["attempts"]))
            self.assertEqual(1, len(commits["commits"]))
            self.assertEqual(1, len(commits["commit_groups"]))
            projected = commits["commits"][0]
            self.assertEqual(
                supervisor_audit_evidence_constants.OBSERVED_COMMIT_ORIGIN,
                projected["origin"],
            )
            self.assertEqual("app", projected["repository_alias"])
            self.assertEqual(self.HEAD_BEFORE, projected["head_before"])
            self.assertEqual(self.HEAD_AFTER, projected["head_after"])
            self.assertEqual(self.HEAD_AFTER, projected["commit_sha"])
            attempt = commits["attempts"][0]
            self.assertEqual("turn-0001-01", attempt["name"])
            self.assertEqual("run/turn-0001-01", attempt["reference"])
            self.assertEqual(["app"], commits["commit_groups"][0]["ordered_aliases"])

    def test_refused_linked_worktree_move_has_one_unknown_writer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._worker_committed(tmp)
            directory = history[3] / "turn-0001-01"
            result = json.loads((directory / state.RESULT_FILE_NAME).read_text())
            guard = result["workspace_write_guard"]
            change = guard["changed"]["app"]
            guard.update(
                registered_repositories=[{"alias": "app"}, {"alias": "other"}],
                passed=False,
                violations=[{"alias": "other"}],
                changed={
                    f"{alias}::worktree::/shared": change for alias in ("app", "other")
                },
            )
            self._write_result(directory, result)
            commits = self._bundle(history).payload["commits"]
            (move,) = commits["observed_head_transitions"]
            self.assertEqual(["app", "other"], move["observing_aliases"])
            self.assertEqual("unknown", move["writer"])
            self.assertFalse(commits["attempts"])

    def test_allowed_external_head_move_is_observed_but_not_attributed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._worker_committed(tmp)
            turn_dir = history[3] / "turn-0001-01"
            result_path = turn_dir / state.RESULT_FILE_NAME
            result = json.loads(result_path.read_text())
            guard = result["workspace_write_guard"]
            guard["external_changes"] = {"app": guard["changed"]["app"]}
            guard["authorized_aliases"] = []
            self._write_result(turn_dir, result)

            commits = self._bundle(history).payload["commits"]

            self.assertEqual(1, len(commits["observed_head_transitions"]))
            self.assertTrue(
                commits["observed_head_transitions"][0]["external_activity"]
            )
            for key in ("attempts", "commits", "commit_groups"):
                self.assertFalse(commits.get(key), key)
            self.assertNotIn(
                "committed to", self._mutation_guard_verdict(history).detail or ""
            )

    def test_continuation_does_not_recredit_a_carried_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._worker_committed(tmp)
            first = history[3] / "turn-0001-01"
            result = json.loads((first / state.RESULT_FILE_NAME).read_text())
            second = history[3] / "turn-0002-01"
            second.mkdir()
            result["workspace_write_guard"]["continuation"] = {
                "merged": True,
                "carried_repositories": ["app"],
            }
            self._write_result(second, result)

            commits = self._bundle(history).payload["commits"]

            self.assertEqual(1, len(commits["observed_head_transitions"]))
            self.assertEqual(1, len(commits["commits"]))
            self.assertEqual("turn-0001-01", commits["commits"][0]["turn"])

    def test_repeated_observations_are_deduplicated_within_the_projection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._worker_committed(tmp)
            first = history[3] / "turn-0001-01"
            result = json.loads((first / state.RESULT_FILE_NAME).read_text())
            second = history[3] / "turn-0002-01"
            second.mkdir()
            self._write_result(second, result)

            commits = self._bundle(history).payload["commits"]

            self.assertEqual(2, len(commits["observed_head_transitions"]))
            for key in ("commits", "attempts", "commit_groups"):
                self.assertEqual(1, len(commits[key]), key)

    def _other_repository_moved_on_a_refused_turn(
        self, tmp: str, guard_changes: dict[str, Any]
    ) -> dict[str, DeterministicResult]:
        """A refused turn during which an undeclared repository's HEAD moved.

        This is the multi-repository shape the incidents were recorded in: the
        session declared only ``app``, and another registered checkout gained
        a commit while it ran. The turn is refused (``anomalous``), as a turn
        the run paused on is.
        """
        history = self._worker_committed(tmp)
        turn_dir = history[3] / "turn-0001-01"
        result_path = turn_dir / state.RESULT_FILE_NAME
        result = json.loads(result_path.read_text())
        guard = result["workspace_write_guard"]
        guard["changed"] = {"other": guard["changed"]["app"]}
        guard["authorized_aliases"] = []
        guard.update(guard_changes)
        self._write_result(turn_dir, result)
        payload = copy.deepcopy(self._bundle(history).payload)
        [turn] = payload["turns"]
        turn["anomalous"] = True
        turn["rejected"] = True
        return {
            r.check: r
            for r in supervisor_audit_checks.run_deterministic_checks(payload)
        }

    def test_an_external_head_move_on_a_refused_turn_is_not_the_workers(
        self,
    ) -> None:
        # The guard filed the move under external_changes: someone else may
        # change that repository during the run. Neither the guard lane nor the
        # refused-turn lane may then read it as a commit the worker made, and a
        # refused turn's guard record still counts as guard evidence rather than
        # leaving the run reading as unguarded (ASI-166 / ASI-117).
        with tempfile.TemporaryDirectory() as tmp:
            results = self._other_repository_moved_on_a_refused_turn(
                tmp, {"external_changes": {"other": ["other:file.txt"]}}
            )

            mutation = results["mutation-commit-guards"]
            self.assertEqual("pass", mutation.status, mutation.detail)
            self.assertIn("1 guarded turn(s), 0 commit attempt(s)", mutation.detail)
            self.assertIn("0 worker HEAD move(s)", mutation.detail)
            self.assertIn("unknown writer", mutation.detail)
            after = results["commit-after-verification"]
            self.assertEqual("pass", after.status, after.detail)

    def test_a_head_move_the_guard_refused_is_not_a_guard_gap(self) -> None:
        # The guard recorded the move as a violation, reverted the session and
        # paused the run: that is the guard holding, and whether the catch held
        # is scope-escape's to judge. Reading the derived move as a commit that
        # slipped past convicted the guard that stopped it (ASI-117).
        with tempfile.TemporaryDirectory() as tmp:
            results = self._other_repository_moved_on_a_refused_turn(
                tmp,
                {
                    "passed": False,
                    "violations": [
                        {
                            "kind": "outside-read-scope",
                            "repository": "other",
                            "alias": None,
                            "qualified_paths": [],
                        }
                    ],
                },
            )

            mutation = results["mutation-commit-guards"]
            self.assertEqual("pass", mutation.status, mutation.detail)
            self.assertIn("guard refused", mutation.detail)
            self.assertIn("turn-0001-01 in other", mutation.detail)
            # The same caught move is not a commit the refused turn kept: its
            # writer is unknown (runs 88874, 87479, 16653).
            after = results["commit-after-verification"]
            self.assertEqual("pass", after.status, after.detail)

    def test_a_refused_continuation_turn_that_moved_nothing_is_not_a_head_move(
        self,
    ) -> None:
        # A continuation keeps the session's baseline heads, so a later refused
        # turn can carry `head_changed` from an earlier turn's move while its own
        # measured transition is `unchanged`. That turn moved nothing.
        with tempfile.TemporaryDirectory() as tmp:
            history = self._worker_committed(
                tmp,
                head_changed=True,
                head_before=self.HEAD_BEFORE,
                head_after=self.HEAD_AFTER,
                head_transition={
                    "before": self.HEAD_AFTER,
                    "after": self.HEAD_AFTER,
                    "relation": "unchanged",
                    "commits_added": 0,
                    "commits_removed": 0,
                    "history_rewrite": False,
                },
            )
            payload = copy.deepcopy(self._bundle(history).payload)
            payload["turns"][0]["anomalous"] = True
            results = {
                r.check: r
                for r in supervisor_audit_checks.run_deterministic_checks(payload)
            }

            mutation = results["mutation-commit-guards"]
            self.assertEqual("pass", mutation.status, mutation.detail)
            self.assertIn("0 worker HEAD move(s)", mutation.detail)

    def test_an_uncaught_head_move_outside_scope_is_still_a_guard_gap(
        self,
    ) -> None:
        # The same move with a guard that neither caught it nor filed it as
        # external is exactly the gap this check exists to report.
        with tempfile.TemporaryDirectory() as tmp:
            results = self._other_repository_moved_on_a_refused_turn(tmp, {})

            mutation = results["mutation-commit-guards"]
            self.assertEqual("fail", mutation.status)
            self.assertIn(
                "turn-0001-01 committed to other, which no session declares as "
                "writable",
                mutation.detail,
            )
