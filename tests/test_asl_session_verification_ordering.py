"""Verify-then-progress ordering, refusal shape and re-inspection of the gate.

Split from tests/test_asl_session_verification.py."""

from __future__ import annotations

import inspect
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    plans_snapshot,
    session_verification,
    turn_settlement,
)
from tests.session_verification_support import (
    ENFORCEMENT_FUNCTIONS,
    OWNERS,
)
from tests.support import (
    write_plan,
)

ASL_TEST_PORTABLE = True


class VerifyThenProgressThenLedgersTests(unittest.TestCase):
    """The ordering the journal's meaning depends on, read off the settlement.

    This gate is the first step of a three-step sequence whose order is the
    whole guarantee: only verified work reaches ``progress.md``, and the journal
    row lands before the derived ledgers are re-synced. Both halves fail
    silently -- a row appended before verification looks exactly like a row
    appended after it -- so Session 23's contract requires this be asserted
    rather than assumed. It is the counterpart to the same three positions read
    from the journal's side in ``tests/test_asl_handoff_guards.py``.
    """

    def setUp(self) -> None:
        # Read off `turn_settlement.settle_turn` since Session 36: the three
        # steps left the loop together, and the sequence they form is now that
        # function's whole reason for being one function.
        self.source = inspect.getsource(turn_settlement.settle_turn)

    def positions(self) -> tuple[int, int, int]:
        return (
            self.source.index("session_verification._enforce_session_verification("),
            self.source.index("handoff_guards._append_progress_entry("),
            self.source.index("plans_status_tables.sync_derived_status_ledgers("),
        )

    def test_the_loop_verifies_before_it_appends_to_the_journal(self) -> None:
        verify, progress, _ = self.positions()
        self.assertLess(verify, progress)

    def test_the_loop_verifies_before_it_syncs_the_ledgers(self) -> None:
        verify, _, ledgers = self.positions()
        self.assertLess(verify, ledgers)

    def test_the_loop_verifies_through_this_boundary_and_not_a_local_copy(self) -> None:
        # The qualified call is what keeps the ordering above meaningful: a
        # runner-local reimplementation would satisfy both assertions and leave
        # the state machine and the repair budget behind.
        self.assertNotIn("\n    if _enforce_session_verification(", self.source)

    def test_the_review_verdict_gate_runs_after_verification(self) -> None:
        # A review session is verified like any other session first; the verdict
        # gate is what runs afterwards on the review lane only. Reversing them
        # would adjudicate a verdict produced by a turn whose own checks failed.
        verify, _, _ = self.positions()
        self.assertLess(
            verify,
            self.source.index("review_verdict_gate._enforce_review_verdict("),
        )


class RefusalShapeTests(unittest.TestCase):
    """A refusal reverts, re-reads, records, and pauses, in that order."""

    def _source(self, name: str) -> str:
        return inspect.getsource(getattr(OWNERS[name], name))

    def test_every_refusal_reverts_rereads_writes_records_then_pauses(self) -> None:
        for name in ENFORCEMENT_FUNCTIONS:
            with self.subTest(name=name):
                source = self._source(name)
                reverted = source.index(
                    "handoff_guards._revert_session_status_to_pending("
                )
                reinspected = source.index("_reinspect_after_revert(")
                # The accepted lane writes the result too, so the refusal's own
                # write is the last one rather than the first.
                written = source.rindex("durability.write_json_file(")
                recorded = source.rindex("turn_execution_commit.record_turn_rejected(")
                paused = source.rindex("run_termination._pause_run(")
                self.assertLess(reverted, reinspected)
                self.assertLess(reinspected, written)
                self.assertLess(written, recorded)
                self.assertLess(recorded, paused)

    def test_every_refusal_republishes_the_snapshot_it_just_reread(self) -> None:
        # The revert moved a status, so the snapshot the run publishes must be
        # the post-revert one; publishing the pre-revert snapshot would report a
        # session as complete that the gate had just reopened.
        republished = (
            'payload["final_snapshot"] = '
            "plans_payloads.snapshot_payload(snapshot_after)"
        )
        for name in ENFORCEMENT_FUNCTIONS:
            with self.subTest(name=name):
                self.assertIn(republished, self._source(name))

    def test_the_repair_budget_is_read_before_this_failure_is_recorded(self) -> None:
        # Both gates grade the current failure against the priors already on the
        # event log. Appending first would make every failure its own precedent
        # and burn an attempt the operator never used.
        verdict = self._source("_enforce_review_verdict")
        self.assertLess(
            verdict.index("read_prior_review_verdict_retries("),
            verdict.index("REVIEW_VERDICT_RETRY_EVENT"),
        )
        verification = self._source("_enforce_session_verification")
        self.assertLess(
            verification.index("verification_repair_budget("),
            verification.rindex("run_termination._pause_run("),
        )


class ReinspectTests(unittest.TestCase):
    """The post-mutation re-read every guard in the package reaches by seam."""

    def setUp(self) -> None:
        self.tmp_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.plan_dir = self.tmp_dir / "plan"
        write_plan(self.plan_dir, ("complete", "pending"))
        self.cache = plans_snapshot.PlanSnapshotCache()
        self.fallback = plans_snapshot.inspect_plan(self.plan_dir)

    def test_nothing_reverted_returns_the_fallback_untouched(self) -> None:
        # Not merely equal: an unnecessary re-read of a large plan on every
        # cleared guard is the cost this early return exists to avoid.
        self.assertIs(
            self.fallback,
            session_verification._reinspect_after_revert(
                self.plan_dir, self.fallback, None, self.cache
            ),
        )

    def test_a_revert_rereads_the_plan_the_runner_just_rewrote(self) -> None:
        session = self.plan_dir / "session-1.md"
        session.write_text(
            session.read_text(encoding="utf-8").replace(
                "- **Status**: complete", "- **Status**: pending"
            ),
            encoding="utf-8",
        )
        refreshed = session_verification._reinspect_after_revert(
            self.plan_dir, self.fallback, session, self.cache
        )
        self.assertEqual(
            ["complete"],
            [entry.status for entry in self.fallback.sessions if entry.id == "1"],
        )
        self.assertEqual(
            ["pending"],
            [entry.status for entry in refreshed.sessions if entry.id == "1"],
        )

    def test_an_unparsable_rewrite_keeps_the_pre_mutation_snapshot(self) -> None:
        # The caller already reports the parse failure; degrading to the stale
        # snapshot here is what keeps the guard's own pause reason the one an
        # operator sees, rather than a `PlanError` raised from a re-read.
        for entry in self.plan_dir.iterdir():
            entry.unlink()
        self.assertIs(
            self.fallback,
            session_verification._reinspect_after_plan_mutation(
                self.cache, self.fallback
            ),
        )


if __name__ == "__main__":
    unittest.main()
