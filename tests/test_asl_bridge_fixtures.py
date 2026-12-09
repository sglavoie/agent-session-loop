"""The live bridge measured against the canonical contract corpus.

The corpus under ``tests/fixtures/agent_mux_contract`` is the shared contract
between this repository and the Agent Mux daemon, which vendors a byte-identical
copy and validates the same documents in Go. This module is the Python half: it
proves that the frames :mod:`agent_session_loop.bridge` actually produces
validate against the same schemas, and carry the same closed vocabularies, that
the Go client is compiled against.

The fixtures themselves cannot name the live contract set — a document whose
digest is part of the corpus digest cannot contain that digest — so they carry a
placeholder and this module substitutes the real identifier when it compares a
served frame against a checked-in one.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from typing import Any

from agent_session_loop import agent_mux_contract as contract
from agent_session_loop import (
    agent_mux_projection,
    bridge_protocol,
    bridge_session,
    bridge_workers,
)
from tests.support_bridge_fixtures import (
    QUESTION_KEYS,
    ROW_KEYS,
    capabilities,
    fixture,
    problems,
    request,
    resolved,
    session_over_an_empty_corpus,
)

ASL_TEST_PORTABLE = True


class ContractVocabularyTests(unittest.TestCase):
    def test_the_bridge_serves_the_corpus_it_ships_with(self) -> None:
        manifest = contract.read_manifest()

        self.assertEqual(
            agent_mux_projection.CONTRACT_SET_ID, contract.contract_set_id()
        )
        self.assertEqual(
            agent_mux_projection.CONTRACT_SET_ID, manifest["current_contract_set_id"]
        )

    def test_the_manifest_pins_the_live_protocol_vocabulary(self) -> None:
        declared = capabilities()

        self.assertEqual(list(bridge_session.CAPABILITIES), declared["bridge_methods"])
        self.assertEqual(
            list(bridge_protocol.MUTATION_METHODS), declared["bridge_mutation_methods"]
        )
        self.assertEqual(list(bridge_protocol.EVENT_NAMES), declared["bridge_events"])
        self.assertEqual(
            list(bridge_protocol.ERROR_CODES), declared["bridge_error_codes"]
        )

    def test_the_component_versions_the_contract_set_pins(self) -> None:
        components = contract.current_contract_set(contract.read_manifest())[
            "components"
        ]

        self.assertEqual(
            bridge_protocol.PROTOCOL_VERSION,
            components[contract.COMPONENT_BRIDGE_PROTOCOL]["schema_version"],
        )

    def test_every_mutation_method_is_a_capability_with_a_handler(self) -> None:
        for method in bridge_protocol.MUTATION_METHODS:
            with self.subTest(method=method):
                self.assertIn(method, bridge_session.CAPABILITIES)
                self.assertIn(method, bridge_session.METHOD_HANDLERS)

    def test_events_are_not_advertised_as_callable_methods(self) -> None:
        """Protocol 1 mixed the two; a client could not tell them apart."""
        self.assertEqual(
            set(), set(bridge_protocol.EVENT_NAMES) & set(bridge_session.CAPABILITIES)
        )

    def test_protocol_2_appends_error_codes_and_removes_none(self) -> None:
        self.assertEqual(
            [
                bridge_protocol.ERROR_CONTRACT_SET_MISMATCH,
                bridge_protocol.ERROR_STALE_SNAPSHOT,
            ],
            list(bridge_protocol.ERROR_CODES[-2:]),
        )


class HelloTests(unittest.TestCase):
    def test_the_served_hello_validates_against_the_canonical_schema(self) -> None:
        self.assertEqual([], problems(bridge_session.hello_payload(), "hello"))

    def test_the_served_hello_matches_the_canonical_fixture(self) -> None:
        expected = resolved(fixture("hello")["document"])
        served = bridge_session.hello_payload()

        self.assertEqual(set(expected), set(served))
        for key in expected:
            if key == "asl_version":
                # Pinning the version would make every release a contract edit.
                self.assertIsInstance(served[key], str)
                continue
            self.assertEqual(expected[key], served[key], key)

    def test_the_hello_names_the_contract_set_rather_than_each_component(
        self,
    ) -> None:
        """One identifier pins every component version, so they cannot drift."""
        self.assertEqual(
            agent_mux_projection.CONTRACT_SET_ID,
            bridge_session.hello_payload()["contract_set_id"],
        )
        self.assertTrue(bridge_session.hello_payload()["handshake_required"])

    def test_a_protocol_1_hello_is_rejected_by_the_canonical_schema(self) -> None:
        retired = fixture("hello-protocol-1", valid=False)

        self.assertEqual(
            [contract.REASON_CONST_MISMATCH],
            problems(resolved(retired["document"]), retired["root"]),
        )


class SnapshotTests(unittest.TestCase):
    def test_a_served_snapshot_validates_against_the_canonical_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session, _, _ = session_over_an_empty_corpus(tmp)
            response = request(session, "runs.snapshot", request_id="req-2")

        self.assertEqual([], problems(response, "runs_snapshot_response"))
        self.assertTrue(response["ok"])
        self.assertEqual(
            agent_mux_projection.CONTRACT_SET_ID, response["result"]["contract_set_id"]
        )

    def test_a_served_snapshot_carries_the_canonical_result_keys(self) -> None:
        expected = set(fixture("runs-snapshot")["document"]["result"])
        with tempfile.TemporaryDirectory() as tmp:
            session, _, _ = session_over_an_empty_corpus(tmp)
            served = session.runs_snapshot()

        self.assertEqual(expected, set(served))

    def test_the_snapshot_fixture_rows_carry_exactly_the_projected_keys(
        self,
    ) -> None:
        result = fixture("runs-snapshot")["document"]["result"]

        self.assertEqual(bridge_protocol.PROTOCOL_VERSION, result["protocol"])
        self.assertEqual(len(result["rows"]), result["row_count"])
        for row in result["rows"]:
            self.assertEqual(ROW_KEYS, set(row))
            self.assertIn(row["primary_state"], bridge_protocol.ACTIVE_PRIMARY_STATES)
            self.assertLessEqual(set(row["actions"]), set(bridge_session.CAPABILITIES))
            if row["question"] is not None:
                self.assertEqual(QUESTION_KEYS, set(row["question"]))
                self.assertIn(
                    row["question"]["context_kind"], bridge_protocol.CONTEXT_KINDS
                )

    def test_the_cadence_block_lets_a_client_label_its_own_staleness(self) -> None:
        cadence = fixture("runs-snapshot")["document"]["result"]["projection"]

        self.assertEqual(set(bridge_workers.PROJECTION_KEYS), set(cadence))
        self.assertEqual(
            bridge_protocol.POLL_INTERVAL_SECONDS, cadence["interval_seconds"]
        )
        # The declared floor is the one number a client must not believe: the
        # fixture is a corpus that cannot be walked inside it.
        self.assertGreater(
            cadence["observed_interval_seconds"], cadence["interval_seconds"]
        )
        self.assertEqual(
            cadence["build_seconds"]
            + cadence["age_seconds"]
            + cadence["observed_interval_seconds"],
            cadence["staleness_bound_seconds"],
        )

    def test_the_snapshot_fixture_carries_no_question_or_reply_body(self) -> None:
        forbidden_keys = {"body", "text", "reply", "answer", "note", "url", "token"}
        document = fixture("runs-snapshot")["document"]
        raw = json.dumps(document)

        self.assertNotIn(fixture("question-body")["document"]["result"]["body"], raw)
        pending: list[Any] = [document]
        while pending:
            node = pending.pop()
            if isinstance(node, dict):
                self.assertEqual(set(), forbidden_keys & set(node))
                pending.extend(node.values())
            elif isinstance(node, list):
                pending.extend(node)
