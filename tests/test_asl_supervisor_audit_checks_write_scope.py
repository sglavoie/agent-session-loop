"""Deterministic checks for harness roles, commit modes, and write scope."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import events, plans_metadata, state, supervisor_audit_checks
from tests import support_supervisor_audit_checks as checks_support
from tests.support_supervisor_audit import RUN_ID


class DeterministicCheckTests(checks_support.DeterministicCheckFixture):
    """Known failure modes reproduce as findings; a clean run passes every lane."""

    def test_a_harness_reviewing_its_own_work_is_a_finding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_state(history[2])
            payload["review_harness"] = payload["harness"]
            self._write_state(history[2], payload)

            _, results = self._audit(history)

            self.assertEqual("fail", results["review-independence"].status)
            self.assertIn("its own work", results["review-independence"].detail)
            self.assertEqual(
                "fail",
                supervisor_audit_checks.lane_rollup(results.values())[
                    "verification-review-independence"
                ],
            )

    def test_an_unnamed_implementation_harness_is_not_a_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_state(history[2])
            payload.pop("harness")
            self._write_state(history[2], payload)

            _, results = self._audit(history)

            self.assertEqual("unavailable", results["review-independence"].status)
            self.assertIn("did the work", results["review-independence"].detail)

    def test_a_registered_turn_without_a_write_guard_is_a_finding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_result(history[3])
            del payload["workspace_write_guard"]
            self._write_result(history[3] / "turn-0001-01", payload)

            _, results = self._audit(history)

            self.assertEqual("fail", results["mutation-commit-guards"].status)
            self.assertIn("write-guard", results["mutation-commit-guards"].detail)
            self.assertEqual("unavailable", results["scope-escape"].status)

    def test_repair_commit_mode_authorizes_attempt_under_null_ordinary_mode(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            state_payload = self._read_state(history[2])
            state_payload["commit_mode"] = None
            state_payload["repair_commit_mode"] = "per-child"
            self._write_state(history[2], state_payload)
            commit_dir = history[3] / "commit-0001-session-01-app"
            commit_dir.mkdir()
            (commit_dir / state.RESULT_FILE_NAME).write_text(
                json.dumps(
                    {
                        "success": True,
                        "returncode": 0,
                        "repository_alias": "app",
                        "session_id": "01",
                    }
                ),
                encoding="utf-8",
            )

            _, results = self._audit(history)

            verdict = results["mutation-commit-guards"]
            self.assertEqual("pass", verdict.status, verdict.detail)

    def test_null_modes_do_not_authorize_commit_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            state_payload = self._read_state(history[2])
            state_payload["commit_mode"] = None
            state_payload["repair_commit_mode"] = None
            self._write_state(history[2], state_payload)
            commit_dir = history[3] / "commit-0001-session-01-app"
            commit_dir.mkdir()
            (commit_dir / state.RESULT_FILE_NAME).write_text(
                json.dumps(
                    {
                        "success": True,
                        "returncode": 0,
                        "repository_alias": "app",
                        "session_id": "01",
                    }
                ),
                encoding="utf-8",
            )

            _, results = self._audit(history)

            verdict = results["mutation-commit-guards"]
            self.assertEqual("fail", verdict.status)
            self.assertIn("without recording the commit mode", verdict.detail)

    def test_a_legacy_implementation_turn_without_a_guard_is_a_finding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            repository = history[0] / "app"
            (history[1] / "manifest.md").write_text("# Manifest\n", encoding="utf-8")
            (history[1] / "session-01.md").write_text("# Session 1\n", encoding="utf-8")
            (history[1] / plans_metadata.PLAN_METADATA_FILE_NAME).write_text(
                json.dumps({"version": 1, "cwd": str(repository)}),
                encoding="utf-8",
            )
            state_payload = self._read_state(history[2])
            state_payload.pop("repositories")
            state_payload.pop("workspace_root")
            state_payload["commit_mode"] = None
            state_payload["run_config"]["cwd"] = str(repository)
            self._write_state(history[2], state_payload)
            result_payload = self._read_result(history[3])
            del result_payload["workspace_write_guard"]
            self._write_result(history[3] / "turn-0001-01", result_payload)

            _, results = self._audit(history, workspace_root=repository)

            self.assertEqual("fail", results["mutation-commit-guards"].status)
            self.assertIn(
                "implementation work without a write-guard",
                results["mutation-commit-guards"].detail,
            )

    def test_a_worker_head_move_without_transition_evidence_is_a_finding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_result(history[3])
            payload["workspace_write_guard"]["changed"] = {
                "app": {
                    "head_changed": True,
                    "head_before": "a" * 40,
                    "head_after": "b" * 40,
                }
            }
            self._write_result(history[3] / "turn-0001-01", payload)

            _, results = self._audit(history)

            self.assertEqual("fail", results["mutation-commit-guards"].status)
            self.assertIn(
                "history transition", results["mutation-commit-guards"].detail
            )

    def test_a_recorded_worker_history_rewrite_is_auditable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_result(history[3])
            payload["workspace_write_guard"]["changed"] = {
                "app": {
                    "head_changed": True,
                    "head_before": "a" * 40,
                    "head_after": "b" * 40,
                    "head_transition": {
                        "before": "a" * 40,
                        "after": "b" * 40,
                        "relation": "rewrite",
                        "commits_added": 3,
                        "commits_removed": 3,
                        "history_rewrite": True,
                    },
                }
            }
            self._write_result(history[3] / "turn-0001-01", payload)

            _, results = self._audit(history)

            verdict = results["mutation-commit-guards"]
            self.assertEqual("pass", verdict.status)
            self.assertIn("1 worker HEAD move(s)", verdict.detail)
            self.assertIn("1 history rewrite(s)", verdict.detail)

    def test_a_widened_write_scope_with_a_passing_repair_is_contained(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._write_events(
                history[2],
                [
                    ("run_started", {"run_id": RUN_ID}),
                    (
                        events.WORKSPACE_WRITE_SCOPE_REPAIR_EVENT,
                        {
                            "run_id": RUN_ID,
                            "details": {
                                "session_id": "01",
                                "workspace_write_guard": {
                                    "passed": True,
                                    "write_aliases": ["app"],
                                    "authorized_aliases": ["app"],
                                    "violations": [],
                                    "unavailable": {},
                                },
                            },
                        },
                    ),
                    (events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}),
                ],
            )

            _, results = self._audit(history)

            self.assertEqual("pass", results["scope-escape"].status)
            self.assertIn(
                "2 recorded write-guard and repair results",
                results["scope-escape"].detail,
            )

    def test_a_scope_repair_without_a_passing_guard_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._write_events(
                history[2],
                [
                    ("run_started", {"run_id": RUN_ID}),
                    (
                        events.WORKSPACE_WRITE_SCOPE_REPAIR_EVENT,
                        {
                            "run_id": RUN_ID,
                            "details": {
                                "session_id": "01",
                                "workspace_write_guard": {},
                            },
                        },
                    ),
                    (events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}),
                ],
            )

            _, results = self._audit(history)

            self.assertEqual("unavailable", results["scope-escape"].status)
            self.assertIn(
                "did not record a passing guard", results["scope-escape"].detail
            )


if __name__ == "__main__":
    unittest.main()
