"""Bridge handshake and mutation-gate behaviour against the contract corpus.

Split from tests/test_asl_bridge_fixtures.py; the corpus helpers are in
tests/support_bridge_fixtures.py."""

from __future__ import annotations

import tempfile
import unittest
from typing import Any

from agent_session_loop import (
    agent_mux_projection,
    bridge_projection,
    bridge_protocol,
    bridge_session,
    intervention,
)
from tests.support_bridge_fixtures import (
    fixture,
    problems,
    request,
    resolved,
    schema,
    session_over_an_empty_corpus,
)

ASL_TEST_PORTABLE = True


class HandshakeTests(unittest.TestCase):
    def test_a_matching_handshake_validates_and_enables_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session, snapshots, _ = session_over_an_empty_corpus(tmp)
            response = request(
                session,
                bridge_protocol.METHOD_HANDSHAKE,
                {
                    "contract_set_id": agent_mux_projection.CONTRACT_SET_ID,
                    "snapshot_digest": snapshots[-1]["digest"],
                },
            )

        self.assertEqual([], problems(response, "handshake_response"))
        self.assertEqual(
            resolved(fixture("handshake-accepted")["document"]["result"]).keys(),
            response["result"].keys(),
        )
        self.assertTrue(response["result"]["mutations_enabled"])
        self.assertEqual(
            agent_mux_projection.CONTRACT_SET_ID, response["result"]["contract_set_id"]
        )
        self.assertEqual(snapshots[-1]["digest"], response["result"]["snapshot_digest"])

    def test_a_handshake_against_a_snapshot_the_bridge_no_longer_holds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session, snapshots, _ = session_over_an_empty_corpus(tmp)
            response = request(
                session,
                bridge_protocol.METHOD_HANDSHAKE,
                {
                    "contract_set_id": agent_mux_projection.CONTRACT_SET_ID,
                    "snapshot_digest": "f" * 64,
                },
            )

        self.assertEqual([], problems(response, "handshake_response"))
        self.assertFalse(response["result"]["mutations_enabled"])
        # Reads continue: the client is told which digest it should refresh to.
        self.assertEqual(snapshots[-1]["digest"], response["result"]["snapshot_digest"])

    def test_a_foreign_contract_set_is_refused_once_and_not_retryable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session, _, _ = session_over_an_empty_corpus(tmp)
            response = request(
                session,
                bridge_protocol.METHOD_HANDSHAKE,
                {"contract_set_id": "asl-amx-1.deadbeefdeadbeef"},
            )
            # A mismatch must not cost the client its read-only access.
            reads = request(session, "runs.snapshot", request_id="req-2")

        self.assertEqual([], problems(response, "error_response"))
        self.assertFalse(response["ok"])
        self.assertEqual(
            bridge_protocol.ERROR_CONTRACT_SET_MISMATCH, response["error"]["code"]
        )
        self.assertFalse(response["error"]["retryable"])
        self.assertEqual(
            agent_mux_projection.CONTRACT_SET_ID,
            response["error"]["details"]["contract_set_id"],
        )
        self.assertTrue(reads["ok"])

    def test_the_refusal_message_is_stable_and_quotes_nothing(self) -> None:
        """A compatibility reason reaches an operator's screen verbatim."""
        with tempfile.TemporaryDirectory() as tmp:
            session, _, _ = session_over_an_empty_corpus(tmp)
            first = request(
                session,
                bridge_protocol.METHOD_HANDSHAKE,
                {"contract_set_id": "asl-amx-1.deadbeefdeadbeef"},
            )
            second = request(
                session,
                bridge_protocol.METHOD_HANDSHAKE,
                {"contract_set_id": "asl-amx-1.0123456789abcdef"},
                request_id="req-2",
            )

        self.assertEqual(first["error"]["message"], second["error"]["message"])
        self.assertNotIn("deadbeef", first["error"]["message"])
        self.assertNotIn("0123456789abcdef", second["error"]["message"])


class MutationGateTests(unittest.TestCase):
    def reply_params(self) -> dict[str, Any]:
        return {
            "plan_dir": "/nonexistent/plan",
            "operation_id": "amx-op-1",
            "action_token": "0" * 32,
            "text": "unreachable",
        }

    def test_a_mutation_without_a_handshake_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session, _, _ = session_over_an_empty_corpus(tmp)
            response = request(session, intervention.ACTION_REPLY, self.reply_params())

        self.assertEqual([], problems(response, "error_response"))
        self.assertEqual(
            bridge_protocol.ERROR_CONTRACT_SET_MISMATCH, response["error"]["code"]
        )
        self.assertFalse(response["error"]["retryable"])

    def test_a_mutation_after_the_snapshot_moved_is_refused_as_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session, snapshots, clock = session_over_an_empty_corpus(tmp)
            request(
                session,
                bridge_protocol.METHOD_HANDSHAKE,
                {
                    "contract_set_id": agent_mux_projection.CONTRACT_SET_ID,
                    "snapshot_digest": snapshots[-1]["digest"],
                },
            )
            moved = dict(snapshots[-1])
            moved["warnings"] = ["the corpus moved"]
            moved["digest"] = bridge_projection.snapshot_digest(moved)
            snapshots.append(moved)
            clock.now += 60.0
            response = request(
                session,
                intervention.ACTION_REPLY,
                self.reply_params(),
                request_id="req-2",
            )

        self.assertEqual([], problems(response, "error_response"))
        self.assertEqual(
            bridge_protocol.ERROR_STALE_SNAPSHOT, response["error"]["code"]
        )
        # Retryable in the narrow protocol sense: refresh and handshake again.
        self.assertTrue(response["error"]["retryable"])
        self.assertEqual(
            moved["digest"], response["error"]["details"]["snapshot_digest"]
        )

    def test_reads_survive_a_stale_handshake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session, snapshots, clock = session_over_an_empty_corpus(tmp)
            request(
                session,
                bridge_protocol.METHOD_HANDSHAKE,
                {
                    "contract_set_id": agent_mux_projection.CONTRACT_SET_ID,
                    "snapshot_digest": snapshots[-1]["digest"],
                },
            )
            moved = dict(snapshots[-1])
            moved["warnings"] = ["the corpus moved"]
            moved["digest"] = bridge_projection.snapshot_digest(moved)
            snapshots.append(moved)
            clock.now += 60.0
            reads = request(session, "runs.snapshot", request_id="req-2")

        self.assertTrue(reads["ok"])
        self.assertEqual(moved["digest"], reads["result"]["digest"])

    def test_a_handshake_reissued_against_the_new_digest_re_enables_mutations(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session, snapshots, clock = session_over_an_empty_corpus(tmp)
            moved = dict(snapshots[-1])
            moved["warnings"] = ["the corpus moved"]
            moved["digest"] = bridge_projection.snapshot_digest(moved)
            snapshots.append(moved)
            clock.now += 60.0
            response = request(
                session,
                bridge_protocol.METHOD_HANDSHAKE,
                {
                    "contract_set_id": agent_mux_projection.CONTRACT_SET_ID,
                    "snapshot_digest": moved["digest"],
                },
            )
            # The gate now passes, so the request reaches the service layer and
            # is refused on the plan rather than on the contract.
            mutation = request(
                session,
                intervention.ACTION_REPLY,
                self.reply_params(),
                request_id="req-2",
            )

        self.assertTrue(response["result"]["mutations_enabled"])
        self.assertNotIn(
            mutation["error"]["code"],
            {
                bridge_protocol.ERROR_CONTRACT_SET_MISMATCH,
                bridge_protocol.ERROR_STALE_SNAPSHOT,
            },
        )

    def test_the_request_id_bound_is_the_corpus_bound(self) -> None:
        """Every id the bridge echoes must be one the response schema accepts."""
        self.assertEqual(
            schema()["definitions"]["RequestId"]["maxLength"],
            bridge_protocol.MAX_REQUEST_ID_CHARS,
        )

    def test_methods_outside_the_mutation_list_are_the_reads(self) -> None:
        readable = set(bridge_session.CAPABILITIES) - set(
            bridge_protocol.MUTATION_METHODS
        )
        self.assertEqual(
            {
                bridge_protocol.METHOD_HANDSHAKE,
                "runs.snapshot",
                "question.get",
                bridge_protocol.METHOD_REDIRECT_STATUS,
                bridge_protocol.METHOD_RECOVER_CONVERSATION,
            },
            readable,
        )
