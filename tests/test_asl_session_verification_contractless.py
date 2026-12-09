"""Contract-less sessions driven through the session-verification gate.

Split from tests/test_asl_session_verification.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    verification_transitions,
)
from tests.session_verification_support import (
    Turn,
)
from tests.support import (
    _contract_block,
    read_jsonl,
)

ASL_TEST_PORTABLE = True


class ContractlessSessionTests(unittest.TestCase):
    """A session with no `Verify` recipe, on both sides of the loop-ready flag.

    These are the two gate outcomes reachable without running a check, so they
    are the two this module can assert end to end: the refusal a strict run
    earns, and the waiver `--allow-not-loop-ready` buys. What matters about the
    pair is that they are *different records* -- the waiver has to be legible as
    "nothing was enforced" rather than indistinguishable from a pass.
    """

    def setUp(self) -> None:
        self.tmp_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_a_strict_run_refuses_and_reopens_the_session(self) -> None:
        turn = Turn(self.tmp_dir)
        self.assertTrue(turn.enforce(allow_not_loop_ready=False))
        self.assertEqual("pending", turn.status())
        self.assertEqual(
            verification_transitions.VERIFY_REFUSAL_NO_CONTRACT,
            turn.result()["verification"]["reason"],
        )
        self.assertTrue(turn.result()["verification"]["enforced"])

    def test_the_refusal_names_itself_in_the_handoff_it_reopens(self) -> None:
        turn = Turn(self.tmp_dir)
        turn.enforce(allow_not_loop_ready=False)
        self.assertIn(
            "missing a Completion Contract",
            (turn.plan_dir / "session-1.md").read_text(encoding="utf-8"),
        )

    def test_the_refusal_records_the_rejection_and_then_the_pause(self) -> None:
        turn = Turn(self.tmp_dir)
        turn.enforce(allow_not_loop_ready=False)
        names = [entry["name"] for entry in read_jsonl(turn.event_path)]
        self.assertIn("turn_rejected", names)
        self.assertIn("run_paused", names)
        self.assertLess(names.index("turn_rejected"), names.index("run_paused"))

    def test_the_refusal_publishes_the_snapshot_it_reopened(self) -> None:
        # Publishing the pre-revert snapshot would report the session as
        # complete in the very payload that says the run paused for it.
        turn = Turn(self.tmp_dir)
        turn.enforce(allow_not_loop_ready=False)
        statuses = {
            entry["id"]: entry["status"]
            for entry in turn.payload["final_snapshot"]["sessions"]
        }
        self.assertEqual("pending", statuses["1"])

    def test_a_waived_run_continues_without_claiming_checks_ran(self) -> None:
        turn = Turn(self.tmp_dir)
        self.assertFalse(turn.enforce(allow_not_loop_ready=True))
        self.assertEqual("complete", turn.status())
        verification = turn.result()["verification"]
        self.assertFalse(verification["enforced"])
        self.assertEqual(
            verification_transitions.VERIFY_REFUSAL_NO_CONTRACT,
            verification["reason"],
        )
        self.assertNotIn("passed_count", verification)

    def test_a_waiver_reopens_nothing_and_pauses_nothing(self) -> None:
        turn = Turn(self.tmp_dir)
        turn.enforce(allow_not_loop_ready=True)
        self.assertFalse(turn.event_path.exists())

    def test_a_malformed_contract_outranks_the_loop_ready_waiver(self) -> None:
        # An unreadable recipe is a plan defect, not an absent gate, so
        # `--allow-not-loop-ready` must not wave it through.
        turn = Turn(self.tmp_dir, contract=_contract_block("{not json", session="1"))
        self.assertTrue(turn.enforce(allow_not_loop_ready=True))
        self.assertEqual("pending", turn.status())
        self.assertEqual(
            verification_transitions.VERIFY_REFUSAL_MALFORMED_CONTRACT,
            turn.result()["verification"]["reason"],
        )


if __name__ == "__main__":
    unittest.main()
