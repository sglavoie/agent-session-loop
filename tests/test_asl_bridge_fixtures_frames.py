"""Frame bounds, receipts and links in the contract corpus.

Split from tests/test_asl_bridge_fixtures.py; the corpus helpers are in
tests/support_bridge_fixtures.py."""

from __future__ import annotations

import json
import unittest

from agent_session_loop import agent_mux_contract as contract
from agent_session_loop import (
    agent_mux_projection,
    bridge_protocol,
    intervention,
)
from tests.support_bridge_fixtures import (
    fixture,
)

ASL_TEST_PORTABLE = True


class FrameBoundTests(unittest.TestCase):
    def test_every_canonical_document_is_one_frame_within_the_ceiling(self) -> None:
        for path in contract.fixture_paths(
            contract.COMPONENT_BRIDGE_PROTOCOL, valid=True
        ):
            document = json.loads(path.read_text(encoding="utf-8"))["document"]
            with self.subTest(fixture=path.name):
                encoded = bridge_protocol.encode_frame(document)
                self.assertTrue(encoded.endswith(b"\n"))
                self.assertEqual(1, encoded.count(b"\n"))
                self.assertLessEqual(len(encoded), bridge_protocol.MAX_FRAME_BYTES)

    def test_the_fixtures_carry_a_placeholder_rather_than_the_live_identifier(
        self,
    ) -> None:
        """A document cannot embed a digest computed over its own bytes."""
        for path in contract.fixture_paths(
            contract.COMPONENT_BRIDGE_PROTOCOL, valid=True
        ):
            with self.subTest(fixture=path.name):
                self.assertNotIn(
                    agent_mux_projection.CONTRACT_SET_ID,
                    path.read_text(encoding="utf-8"),
                )


class ReceiptAndLinkTests(unittest.TestCase):
    def test_operation_fixtures_use_the_receipt_vocabulary(self) -> None:
        receipt = fixture("operation-receipt")["document"]["result"]
        event = fixture("operation-updated-event")["document"]

        self.assertEqual(set(receipt), set(event["data"]))
        self.assertIn(receipt["status"], bridge_protocol.OPERATION_STATUSES)
        self.assertIn(
            event["data"]["status"], bridge_protocol.OPERATION_TERMINAL_STATUSES
        )
        # A receipt only ever describes a mutation, so its method is drawn from
        # the gated subset rather than from every capability.
        self.assertIn(receipt["method"], bridge_protocol.MUTATION_METHODS)
        self.assertEqual(bridge_protocol.EVENT_OPERATION_UPDATED, event["event"])

    def test_the_stale_token_fixture_uses_a_declared_code(self) -> None:
        error = fixture("stale-action-token-error")["document"]["error"]

        self.assertIn(error["code"], bridge_protocol.ERROR_CODES)
        self.assertEqual(intervention.REASON_STALE_ACTION_TOKEN, error["code"])
        # A stale token is retryable in the narrow sense the protocol means:
        # refresh the snapshot and reissue. It is not a licence to resubmit the
        # same token, which is why the fixture carries the expected fingerprint.
        self.assertTrue(error["retryable"])
        self.assertIn("expected_fingerprint", error["details"])

    def test_the_runs_changed_event_names_a_declared_event(self) -> None:
        event = fixture("runs-changed-event")["document"]

        self.assertEqual(bridge_protocol.EVENT_RUNS_CHANGED, event["event"])
        self.assertIn(event["event"], bridge_protocol.EVENT_NAMES)
        self.assertEqual(bridge_protocol.PROTOCOL_VERSION, event["protocol"])


if __name__ == "__main__":
    unittest.main()
