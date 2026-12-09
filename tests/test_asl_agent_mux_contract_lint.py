"""The AgentMux contract schema linter refuses the shapes the contract rules out."""

from __future__ import annotations

import unittest
from typing import Any

from agent_session_loop import agent_mux_contract as contract

from ._test_asl_agent_mux_contract_support import reasons

ASL_TEST_PORTABLE = True


class SchemaLintTests(unittest.TestCase):
    """The linter refuses the schema shapes the contract rules out."""

    def _schema(self, **overrides: Any) -> dict[str, Any]:
        schema: dict[str, Any] = {
            "$schema": contract.SCHEMA_MARKER,
            "$id": "asl-amx/example",
            "title": "example",
            "component": contract.COMPONENT_PROJECTION,
            "version": 1,
            "max_document_bytes": 1024,
            "forbidden_property_names": ["body"],
            "body_bearing_pointers": [],
            "roots": {"example": "Example"},
            "definitions": {
                "Example": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"name": {"type": "string", "maxLength": 8}},
                    "required": ["name"],
                }
            },
        }
        schema.update(overrides)
        return schema

    def test_the_example_schema_lints_clean(self) -> None:
        self.assertEqual(contract.lint_schema(self._schema()), [])

    def test_an_open_object_is_refused(self) -> None:
        schema = self._schema()
        del schema["definitions"]["Example"]["additionalProperties"]
        self.assertEqual(
            reasons(contract.lint_schema(schema)), {contract.REASON_SCHEMA_INVALID}
        )

    def test_an_unbounded_string_is_refused(self) -> None:
        schema = self._schema()
        schema["definitions"]["Example"]["properties"]["name"] = {"type": "string"}
        self.assertEqual(
            reasons(contract.lint_schema(schema)), {contract.REASON_SCHEMA_INVALID}
        )

    def test_an_unbounded_array_is_refused(self) -> None:
        schema = self._schema()
        schema["definitions"]["Example"]["properties"]["name"] = {
            "type": "array",
            "items": {"type": "string", "maxLength": 4},
        }
        self.assertEqual(
            reasons(contract.lint_schema(schema)), {contract.REASON_SCHEMA_INVALID}
        )

    def test_an_unknown_keyword_is_refused(self) -> None:
        schema = self._schema()
        schema["definitions"]["Example"]["properties"]["name"]["oneOf"] = []
        self.assertEqual(
            reasons(contract.lint_schema(schema)), {contract.REASON_SCHEMA_INVALID}
        )

    def test_an_unreachable_definition_is_refused(self) -> None:
        schema = self._schema()
        schema["definitions"]["Orphan"] = {"type": "string", "maxLength": 4}
        self.assertEqual(
            reasons(contract.lint_schema(schema)), {contract.REASON_SCHEMA_INVALID}
        )

    def test_an_undeclared_body_bearing_property_is_refused(self) -> None:
        schema = self._schema()
        schema["definitions"]["Example"]["properties"]["body"] = {
            "type": "string",
            "maxLength": 8,
        }
        schema["definitions"]["Example"]["required"] = ["body", "name"]
        problems = contract.lint_schema(schema)
        self.assertEqual(reasons(problems), {contract.REASON_SCHEMA_INVALID})
        self.assertEqual(
            {problem.pointer for problem in problems}, {"/body_bearing_pointers"}
        )

    def test_a_declared_body_bearing_property_lints_clean(self) -> None:
        schema = self._schema(body_bearing_pointers=["/body"])
        schema["definitions"]["Example"]["properties"]["body"] = {
            "type": "string",
            "maxLength": 8,
        }
        schema["definitions"]["Example"]["required"] = ["body", "name"]
        self.assertEqual(contract.lint_schema(schema), [])

    def test_a_stale_exemption_is_refused(self) -> None:
        # The failure mode that matters: an exemption outliving the field it
        # was written for keeps permitting prose nobody declares any more.
        schema = self._schema(body_bearing_pointers=["/result/body"])
        self.assertEqual(
            reasons(contract.lint_schema(schema)), {contract.REASON_SCHEMA_INVALID}
        )
