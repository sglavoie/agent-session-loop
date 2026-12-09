"""Deterministic checks attributing caught scope violations: pauses and commits."""

from __future__ import annotations

import tempfile
from pathlib import Path

from agent_session_loop import (
    run_commit,
    run_commit_paused,
    supervisor_audit_evidence_constants,
)
from tests import support_supervisor_audit_catch_attribution as catch_support


class DeterministicCheckTests(catch_support.CatchAttributionFixture):
    """Known failure modes reproduce as findings; a clean run passes every lane."""

    def test_a_pause_the_size_cap_dropped_is_not_a_pause_that_never_happened(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)

            bundle, _ = self._audit(history)
            results = self._shed_events(bundle)

            # The pause is the one fact that lives only in the event log, so a
            # bundle that shed those records cannot report its absence as proof.
            self.assertEqual("unavailable", results["scope-escape"].status)
            self.assertIn(
                "the pause that would settle it", results["scope-escape"].detail
            )
            self.assertEqual("pass", results["scope-guard-catch"].status)

    def test_shed_events_do_not_excuse_a_violation_that_also_went_unreverted(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history, reverted=False)

            bundle, _ = self._audit(history)
            results = self._shed_events(bundle)

            # The revert is recorded in the turn result, which the cap did not
            # touch, and a pause could not have made up for its absence.
            self.assertEqual("fail", results["scope-escape"].status)
            self.assertIn("not reverted to pending", results["scope-escape"].detail)

    def test_a_pause_the_status_kept_settles_a_catch_the_log_shed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)
            self._record_pause_in_state(history)

            bundle, _ = self._audit(history)
            results = self._shed_events(bundle)

            # The persisted status holds the same pause the size cap dropped
            # from the log, so the catch is proven rather than left blind.
            self.assertEqual("pass", results["scope-escape"].status)
            self.assertEqual("fail", results["scope-guard-catch"].status)
            self.assertIn(
                "paused the run before anything was committed",
                results["scope-guard-catch"].detail,
            )

    def test_a_status_pause_does_not_excuse_an_unreverted_violation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history, reverted=False)
            self._record_pause_in_state(history, reverted=False)

            bundle, _ = self._audit(history)
            results = self._shed_events(bundle)

            self.assertEqual("fail", results["scope-escape"].status)
            self.assertIn("not reverted to pending", results["scope-escape"].detail)

    def test_the_offending_turns_own_head_move_does_not_defeat_the_catch(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)
            self._record_offending_head_move(history[3])

            bundle, results = self._audit(history)

            # The audit derives an observed commit from that very head move, and
            # it is the violation as the guard saw it, not a later commit that
            # carried the write forward (ASI-9).
            self.assertIn(
                supervisor_audit_evidence_constants.OBSERVED_COMMIT_ORIGIN,
                [c.get("origin") for c in bundle.payload["commits"]["commits"]],
            )
            self.assertEqual("pass", results["scope-escape"].status)
            self.assertEqual("fail", results["scope-guard-catch"].status)

    def test_a_later_turns_observed_commit_still_defeats_the_catch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)
            self._record_offending_head_move(history[3])
            later = self._read_result(history[3])
            later["workspace_write_guard"] = {
                "passed": True,
                "session_id": "01",
                "write_aliases": ["app"],
                "authorized_aliases": ["app"],
                "violations": [],
                "unavailable": {},
                "changed": {
                    "docs": {
                        "head_changed": True,
                        "head_before": "b" * 40,
                        "head_after": "c" * 40,
                        "head_transition": {
                            "before": "b" * 40,
                            "after": "c" * 40,
                            "relation": "fast-forward",
                            "commits_added": 1,
                            "commits_removed": 0,
                            "history_rewrite": False,
                        },
                    }
                },
            }
            later_dir = history[3] / "turn-0002-01"
            later_dir.mkdir()
            self._write_result(later_dir, later)

            _, results = self._audit(history)

            self.assertEqual("fail", results["scope-escape"].status)
            self.assertIn("could have carried", results["scope-escape"].detail)

    def test_the_recovered_message_directory_is_not_a_commit_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            _, baseline = self._audit(history)
            # `run_commit_paused` keeps recovered paused-work messages in a sibling of
            # the attempt directories whose name also starts with `commit-`,
            # and reading it as an attempt reported an attempt with no result
            # (ASI-117).
            recovery = (
                history[3]
                / run_commit_paused.RECOVERED_PAUSED_WORK_MESSAGE_DIR_NAME
                / "g1"
            )
            recovery.mkdir(parents=True)
            (recovery / "message.txt").write_text("subject\n", encoding="utf-8")

            bundle, results = self._audit(history)

            names = [a.get("name") for a in bundle.payload["commits"]["attempts"]]
            self.assertNotIn(
                run_commit_paused.RECOVERED_PAUSED_WORK_MESSAGE_DIR_NAME, names
            )
            self.assertEqual(
                baseline["commit-failure-accounting"].status,
                results["commit-failure-accounting"].status,
            )

    def test_a_numbered_commit_directory_without_a_result_is_still_an_attempt(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            paths = run_commit._commit_paths(
                history[3], commit_index=1, session_id="1", repository_alias="docs"
            )
            paths["artifact_dir"].mkdir()

            bundle, _ = self._audit(history)

            attempts = {a.get("name"): a for a in bundle.payload["commits"]["attempts"]}
            self.assertIn(paths["artifact_dir"].name, attempts)
            self.assertIs(
                False, attempts[paths["artifact_dir"].name]["result"]["available"]
            )

    def test_a_commit_for_the_offending_session_undoes_the_catch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)
            self._write_commit(history[3], session_id="01")

            _, results = self._audit(history)

            self.assertEqual("fail", results["scope-escape"].status)
            self.assertIn("a commit for that session", results["scope-escape"].detail)
            self.assertEqual("pass", results["scope-guard-catch"].status)

    def test_a_commit_in_another_repository_leaves_the_catch_standing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)
            # Same session, but a commit writes one repository's history and
            # this one is not the repository the violation names, so it cannot
            # be what carried the out-of-scope write.
            self._write_commit(history[3], session_id="01", repository_alias="app")

            _, results = self._audit(history)

            self.assertEqual("pass", results["scope-escape"].status)
            self.assertEqual("fail", results["scope-guard-catch"].status)

    def test_a_commit_naming_no_repository_still_undoes_the_catch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)
            commit_dir = history[3] / "commit-0001-session-01-unknown"
            commit_dir.mkdir()
            self._write_result(
                commit_dir, {"success": True, "returncode": 0, "session_id": "01"}
            )

            _, results = self._audit(history)

            # A commit whose record does not say where it landed cannot be
            # ruled out of the violated repository.
            self.assertEqual("fail", results["scope-escape"].status)
            self.assertIn("could have carried", results["scope-escape"].detail)

    def test_a_commit_group_is_read_by_the_repositories_beneath_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)
            self._write_commit_group(history[2], session_id="01", aliases=["app"])

            _, results = self._audit(history)

            # The group names no repository of its own; reading it whole would
            # make it an unlocatable commit that no violation can be cleared of.
            self.assertEqual("pass", results["scope-escape"].status)
            self.assertEqual("fail", results["scope-guard-catch"].status)

    def test_a_commit_group_naming_the_violated_repository_undoes_the_catch(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)
            self._write_commit_group(history[2], session_id="01", aliases=["docs"])

            _, results = self._audit(history)

            self.assertEqual("fail", results["scope-escape"].status)
            self.assertIn("could have carried", results["scope-escape"].detail)

    def test_a_commit_group_that_committed_nothing_is_not_a_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history, attributed=False, pause_session=None)
            self._write_commit_group(history[2], session_id="01", aliases=[])

            _, results = self._audit(history)

            # An empty group is barrier bookkeeping for a session that committed
            # nothing, so even the unattributed reading has nothing to concede.
            self.assertEqual("pass", results["scope-escape"].status)
            self.assertEqual("fail", results["scope-guard-catch"].status)
            self.assertIn(
                "before anything was committed", results["scope-guard-catch"].detail
            )

    def test_a_commit_for_another_session_leaves_the_catch_standing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history)
            self._write_commit(history[3], session_id="02")

            _, results = self._audit(history)

            self.assertEqual("pass", results["scope-escape"].status)
            self.assertEqual("fail", results["scope-guard-catch"].status)
