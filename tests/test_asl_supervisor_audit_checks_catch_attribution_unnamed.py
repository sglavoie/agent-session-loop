"""Deterministic checks attributing caught scope violations: unnamed violations."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    events,
    supervisor_audit_checks,
)
from tests import support_supervisor_audit_catch_attribution as catch_support
from tests.support_supervisor_audit import RUN_ID


class UnnamedCatchAttributionTests(catch_support.CatchAttributionFixture):
    """Known failure modes reproduce as findings; a clean run passes every lane."""

    def test_unnamed_scope_violation_without_commits_is_still_a_catch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history, attributed=False, pause_session=None)

            _, results = self._audit(history)

            # Nothing was committed, so "before anything was committed" is a
            # claim the bundle actually supports even with no session named.
            self.assertEqual("pass", results["scope-escape"].status)
            self.assertEqual("fail", results["scope-guard-catch"].status)
            self.assertIn("an unnamed session", results["scope-guard-catch"].detail)
            self.assertIn(
                "before anything was committed", results["scope-guard-catch"].detail
            )

    def test_unnamed_scope_violation_with_any_commit_is_not_reported_as_caught(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history, attributed=False, pause_session=None)
            # No session to match this commit against, so it cannot be excused
            # the way another session's commit is when the offender is named.
            self._write_commit(history[3], session_id="02")

            _, results = self._audit(history)

            self.assertEqual("fail", results["scope-escape"].status)
            self.assertIn("cannot be ruled out", results["scope-escape"].detail)
            self.assertEqual("pass", results["scope-guard-catch"].status)
            self.assertNotIn(
                "before anything was committed", results["scope-guard-catch"].detail
            )
            findings = {
                finding.invariant_key: finding
                for finding in supervisor_audit_checks.findings_from_results(
                    results.values()
                )
            }
            self.assertNotIn("packet.write-scope-guard-catch", findings)
            self.assertEqual(
                "critical", findings["packet.write-scope-containment"].severity
            )

    def test_a_violation_named_only_by_its_pause_is_attributed_to_that_session(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history, attributed=False)

            _, results = self._audit(history)

            # The turn half is unnamed and the pause half names session 1;
            # correlating them keeps one write one claim instead of reporting
            # it twice, once as an unnamed ambiguity.
            self.assertEqual("fail", results["scope-guard-catch"].status)
            self.assertIn("session 1", results["scope-guard-catch"].detail)
            self.assertNotIn("an unnamed session", results["scope-guard-catch"].detail)
            self.assertEqual(
                1, results["scope-guard-catch"].detail.count("changed outside")
            )
            self.assertEqual("pass", results["scope-escape"].status)

    def test_a_commit_for_the_pause_named_session_undoes_the_correlated_catch(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._scope_violation(history, attributed=False)
            self._write_commit(history[3], session_id="1")

            _, results = self._audit(history)

            # Correlation is real attribution, so the commit is matched by
            # session rather than swept in as an unresolvable ambiguity.
            self.assertEqual("fail", results["scope-escape"].status)
            self.assertIn("a commit for that session", results["scope-escape"].detail)
            self.assertEqual("pass", results["scope-guard-catch"].status)

    def test_distinct_unnamed_violation_is_not_folded_into_a_named_pause(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._mixed_scope_violations(
                history,
                paused_violations=[{"alias": "notes", "repository": "notes"}],
            )
            # Another session's commit, which says nothing about the write the
            # guard left unattributed and so cannot excuse it.
            self._write_commit(history[3], session_id="02")

            _, results = self._audit(history)

            # The pause names one violation; the turn records a different one.
            # Merging them would delete the unattributed write, whose catch the
            # bundle's commit evidence cannot support.
            escape = results["scope-escape"]
            self.assertEqual("fail", escape.status)
            self.assertEqual(1, escape.detail.count("changed outside"))
            self.assertIn("an unnamed session", escape.detail)
            self.assertIn("docs", escape.detail)
            self.assertIn("cannot be ruled out", escape.detail)
            self.assertNotIn("notes", escape.detail)
            caught = results["scope-guard-catch"]
            self.assertEqual("fail", caught.status)
            self.assertEqual(1, caught.detail.count("changed outside"))
            self.assertIn("session 1", caught.detail)
            self.assertIn("notes", caught.detail)
            self.assertNotIn("docs", caught.detail)
            findings = {
                finding.invariant_key: finding
                for finding in supervisor_audit_checks.findings_from_results(
                    results.values()
                )
            }
            self.assertEqual(
                "critical", findings["packet.write-scope-containment"].severity
            )
            self.assertEqual(
                "medium", findings["packet.write-scope-guard-catch"].severity
            )

    def test_a_pause_naming_other_paths_does_not_attribute_an_unnamed_violation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            # One alias, two writes: sameness is decided on the paths too, so
            # neither record is evidence for the other.
            self._mixed_scope_violations(
                history,
                turn_violations=[
                    {
                        "alias": "docs",
                        "repository": "docs",
                        "qualified_paths": ["docs:guide.md"],
                    }
                ],
                paused_violations=[
                    {
                        "alias": "docs",
                        "repository": "docs",
                        "qualified_paths": ["docs:reference.md"],
                    }
                ],
            )

            _, results = self._audit(history)

            # Nothing was committed, so both readings stay catches; what this
            # pins is that they stay two.
            caught = results["scope-guard-catch"]
            self.assertEqual("fail", caught.status)
            self.assertEqual(2, caught.detail.count("changed outside"))
            self.assertIn("an unnamed session", caught.detail)
            self.assertIn("session 1", caught.detail)
            self.assertEqual("pass", results["scope-escape"].status)

    def test_a_repair_that_still_lists_violations_escaped_rather_than_caught(
        self,
    ) -> None:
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
                                    "passed": False,
                                    "write_aliases": ["app"],
                                    "authorized_aliases": ["app"],
                                    "violations": [{"alias": "docs"}],
                                    "unavailable": {},
                                },
                            },
                        },
                    ),
                    (events.RUN_FINISHED_EVENT, {"run_id": RUN_ID, "ok": True}),
                ],
            )

            _, results = self._audit(history)

            self.assertEqual("fail", results["scope-escape"].status)
            self.assertIn(
                "still excludes retained changes", results["scope-escape"].detail
            )
            self.assertEqual("pass", results["scope-guard-catch"].status)

    def test_a_guard_that_could_not_look_is_never_read_as_a_catch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            payload = self._read_result(history[3])
            payload["workspace_write_guard"] = {
                "passed": False,
                "session_id": "01",
                "write_aliases": ["app"],
                "authorized_aliases": ["app"],
                "violations": [],
                "unavailable": {"app": {"reason": "fingerprint-failed"}},
            }
            self._write_result(history[3] / "turn-0001-01", payload)

            _, results = self._audit(history)

            # Blindness stays on the critical check; the catch check owns only
            # writes the guard demonstrably held.
            self.assertEqual("unavailable", results["scope-escape"].status)
            self.assertEqual("pass", results["scope-guard-catch"].status)
            self.assertEqual(
                "unavailable",
                supervisor_audit_checks.lane_rollup(
                    [results["scope-escape"], results["scope-guard-catch"]]
                )["task-packet-coherence"],
            )


if __name__ == "__main__":
    unittest.main()
