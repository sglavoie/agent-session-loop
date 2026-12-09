"""The AgentMux contract validator refuses what the real schemas forbid."""

from __future__ import annotations

import json
import unittest
from typing import Any

from agent_session_loop import agent_mux_contract as contract

from ._test_asl_agent_mux_contract_support import reasons

ASL_TEST_PORTABLE = True


class DocumentValidationTests(unittest.TestCase):
    """The validator enforces what the real schemas declare."""

    def setUp(self) -> None:
        self.projection = contract.load_schema(contract.COMPONENT_PROJECTION)
        self.hook = contract.load_schema(contract.COMPONENT_LIFECYCLE_HOOK)
        self.bridge = contract.load_schema(contract.COMPONENT_BRIDGE_PROTOCOL)

    def _fixture(self, component: str, case: str) -> Any:
        for path in contract.fixture_paths(component, valid=True):
            if path.stem == case:
                return json.loads(path.read_text(encoding="utf-8"))["document"]
        raise AssertionError(f"no valid fixture named {case}")

    def _live_turn(self) -> dict[str, Any]:
        return dict(self._fixture(contract.COMPONENT_PROJECTION, "live-turn"))

    def test_a_valid_projection_is_accepted(self) -> None:
        self.assertEqual(
            contract.validate_document(self.projection, self._live_turn()), []
        )

    def test_an_unknown_field_is_rejected(self) -> None:
        document = self._live_turn()
        document["active_session"] = "3"
        problems = contract.validate_document(self.projection, document)
        self.assertEqual(reasons(problems), {contract.REASON_UNKNOWN_FIELD})
        self.assertEqual([problem.pointer for problem in problems], ["/active_session"])

    def test_an_invalid_enum_is_rejected(self) -> None:
        document = self._live_turn()
        document["phase"] = "sleeping"
        self.assertEqual(
            reasons(contract.validate_document(self.projection, document)),
            {contract.REASON_INVALID_ENUM},
        )

    def test_a_boolean_is_not_the_number_a_const_names(self) -> None:
        """Python says ``True == 1``; JSON Schema says a boolean is not a number."""
        document = self._live_turn()
        document["schema_version"] = True
        self.assertEqual(
            reasons(contract.validate_document(self.projection, document)),
            {contract.REASON_CONST_MISMATCH},
        )

    def test_const_and_enum_compare_json_types_not_python_equality(self) -> None:
        schema = {
            "roots": {"doc": "Doc"},
            "forbidden_property_names": [],
            "body_bearing_pointers": [],
            "max_document_bytes": 10000,
            "definitions": {
                "Doc": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["flag", "kind"],
                    "properties": {"flag": {"const": False}, "kind": {"enum": [0, 1]}},
                }
            },
        }
        self.assertEqual(
            contract.validate_document(schema, {"flag": False, "kind": 1.0}), []
        )
        self.assertEqual(
            reasons(contract.validate_document(schema, {"flag": 0, "kind": True})),
            {contract.REASON_CONST_MISMATCH, contract.REASON_INVALID_ENUM},
        )

    def test_an_oversized_string_is_rejected(self) -> None:
        document = self._live_turn()
        document["question_id"] = "q" * 129
        self.assertEqual(
            reasons(contract.validate_document(self.projection, document)),
            {contract.REASON_STRING_TOO_LONG},
        )

    def test_an_oversized_document_is_rejected(self) -> None:
        document = self._live_turn()
        document["run_id"] = "r" * 120
        ceiling = self.projection["max_document_bytes"]
        tight = dict(self.projection, max_document_bytes=64)
        self.assertGreater(ceiling, 64)
        self.assertIn(
            contract.REASON_DOCUMENT_TOO_LARGE,
            reasons(contract.validate_document(tight, document)),
        )

    def test_null_is_refused_where_the_schema_forbids_it(self) -> None:
        document = self._live_turn()
        document["run_id"] = None
        self.assertEqual(
            reasons(contract.validate_document(self.projection, document)),
            {contract.REASON_NULL_NOT_ALLOWED},
        )

    def test_null_is_accepted_where_the_schema_allows_it(self) -> None:
        document = self._live_turn()
        document["workspace_root"] = None
        document["harness"] = None
        self.assertEqual(contract.validate_document(self.projection, document), [])

    def test_a_missing_field_is_rejected(self) -> None:
        document = self._live_turn()
        del document["updated_at"]
        self.assertEqual(
            reasons(contract.validate_document(self.projection, document)),
            {contract.REASON_MISSING_FIELD},
        )

    def test_only_one_utc_timestamp_spelling_is_accepted(self) -> None:
        for spelling in (
            "2026-06-19T14:00:00Z",
            "2026-06-19T14:00:00",
            "2026-06-19T14:00:00+02:00",
            "2026-06-19 14:00:00+00:00",
            "1782230400",
        ):
            with self.subTest(timestamp=spelling):
                document = self._live_turn()
                document["started_at"] = spelling
                self.assertEqual(
                    reasons(contract.validate_document(self.projection, document)),
                    {contract.REASON_INVALID_FORMAT},
                )

    def test_a_noncanonical_path_is_rejected(self) -> None:
        for path in (
            "plans/plan-alpha",
            "/plans/../plans/plan-alpha",
            "/plans/./plan-alpha",
            "/plans//plan-alpha",
            "/plans/plan-alpha/",
        ):
            with self.subTest(path=path):
                document = self._live_turn()
                document["plan_dir"] = path
                self.assertEqual(
                    reasons(contract.validate_document(self.projection, document)),
                    {contract.REASON_INVALID_FORMAT},
                )

    def test_a_body_leak_is_reported_as_a_body_leak(self) -> None:
        # Not as `unknown-field`: the privacy sweep runs before the
        # schema-guided walk precisely so the diagnosis names the real problem.
        document = self._live_turn()
        document["question_body"] = "Should we drop the v1 column?"
        problems = contract.validate_document(self.projection, document)
        self.assertIn(contract.REASON_BODY_NOT_ALLOWED, reasons(problems))
        self.assertIn("/question_body", [problem.pointer for problem in problems])

    def test_a_nested_body_leak_is_found(self) -> None:
        document = json.loads(
            json.dumps(
                self._fixture(contract.COMPONENT_BRIDGE_PROTOCOL, "runs-snapshot")
            )
        )
        document["result"]["rows"][1]["question"] = {"body": "leaked"}
        problems = contract.validate_document(
            self.bridge, document, root="runs_snapshot_response"
        )
        self.assertIn(contract.REASON_BODY_NOT_ALLOWED, reasons(problems))
        self.assertIn(
            "/result/rows/1/question/body", [problem.pointer for problem in problems]
        )

    def test_the_declared_body_pointer_is_the_only_exemption(self) -> None:
        document = json.loads(
            json.dumps(
                self._fixture(contract.COMPONENT_BRIDGE_PROTOCOL, "question-body")
            )
        )
        self.assertEqual(
            contract.validate_document(
                self.bridge, document, root="question_body_response"
            ),
            [],
        )
        moved = json.loads(json.dumps(document))
        moved["result"]["body"] = None
        moved["error_body"] = {"body": "elsewhere"}
        self.assertIn(
            contract.REASON_BODY_NOT_ALLOWED,
            reasons(
                contract.validate_document(
                    self.bridge, moved, root="question_body_response"
                )
            ),
        )

    def test_an_array_ceiling_is_enforced(self) -> None:
        document = json.loads(
            json.dumps(
                self._fixture(contract.COMPONENT_BRIDGE_PROTOCOL, "runs-snapshot")
            )
        )
        document["result"]["warnings"] = [f"w{index}" for index in range(9)]
        self.assertEqual(
            reasons(
                contract.validate_document(
                    self.bridge, document, root="runs_snapshot_response"
                )
            ),
            {contract.REASON_ARRAY_TOO_LONG},
        )

    def test_a_duplicate_array_item_is_rejected(self) -> None:
        document = json.loads(
            json.dumps(self._fixture(contract.COMPONENT_BRIDGE_PROTOCOL, "hello"))
        )
        document["capabilities"] = [*document["capabilities"], "runs.snapshot"]
        self.assertEqual(
            reasons(contract.validate_document(self.bridge, document, root="hello")),
            {contract.REASON_DUPLICATE_ITEM},
        )

    def test_a_naming_a_root_is_required_when_a_schema_has_several(self) -> None:
        document = self._fixture(contract.COMPONENT_BRIDGE_PROTOCOL, "hello")
        self.assertEqual(
            reasons(contract.validate_document(self.bridge, document)),
            {contract.REASON_UNKNOWN_ROOT},
        )
        self.assertEqual(
            reasons(
                contract.validate_document(self.bridge, document, root="not-a-root")
            ),
            {contract.REASON_UNKNOWN_ROOT},
        )

    def test_the_sequence_is_a_string_and_is_not_coerced(self) -> None:
        document = dict(
            self._fixture(contract.COMPONENT_LIFECYCLE_HOOK, "turn-started")
        )
        document["source_sequence"] = 41
        self.assertEqual(
            reasons(contract.validate_document(self.hook, document)),
            {contract.REASON_TYPE_MISMATCH},
        )

    def test_an_integer_satisfies_a_number(self) -> None:
        document = json.loads(
            json.dumps(
                self._fixture(contract.COMPONENT_BRIDGE_PROTOCOL, "runs-snapshot")
            )
        )
        document["result"]["projection"]["age_seconds"] = 0
        self.assertEqual(
            contract.validate_document(
                self.bridge, document, root="runs_snapshot_response"
            ),
            [],
        )

    def test_a_boolean_does_not_satisfy_an_integer(self) -> None:
        document = self._live_turn()
        document["projection_generation"] = True
        self.assertEqual(
            reasons(contract.validate_document(self.projection, document)),
            {contract.REASON_TYPE_MISMATCH},
        )

    def test_the_contract_set_id_format_is_enforced(self) -> None:
        for identity in ("", "asl-amx-1.", "asl-amx-1.NOTHEX0000000000", "deadbeef"):
            with self.subTest(contract_set_id=identity):
                document = self._live_turn()
                document["contract_set_id"] = identity
                self.assertEqual(
                    reasons(contract.validate_document(self.projection, document)),
                    {contract.REASON_INVALID_FORMAT},
                )
