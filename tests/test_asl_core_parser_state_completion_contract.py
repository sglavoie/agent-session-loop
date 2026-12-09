"""Completion contract parsing and check validation.

Split from tests/test_asl_core.py."""

from __future__ import annotations

from agent_session_loop import (
    contracts,
    plans_errors,
)
from tests.asl_core_support import ParserAndStateTestsBase


class ParserAndStateTests(ParserAndStateTestsBase):
    def test_parse_completion_contract_requires_json_fenced_block(self) -> None:
        text = "\n".join(
            [
                "## Completion Contract",
                "",
                "### Done when",
                "- something",
                "",
                "### Verify",
                "",
                "We forgot to add a fenced JSON block.",
                "",
                "## Handoff",
                "- **Status**: pending",
            ]
        )

        with self.assertRaisesRegex(plans_errors.PlanError, "fenced code block"):
            contracts.parse_completion_contract(text, session_id="1")

    def test_parse_completion_contract_rejects_non_json_fence_language(self) -> None:
        text = "\n".join(
            [
                "## Completion Contract",
                "",
                "### Done when",
                "- something",
                "",
                "### Verify",
                "",
                "```yaml",
                "checks: []",
                "```",
                "",
                "## Handoff",
                "- **Status**: pending",
            ]
        )

        with self.assertRaisesRegex(plans_errors.PlanError, "json"):
            contracts.parse_completion_contract(text, session_id="1")

    def test_parse_completion_contract_validates_session_id_field(self) -> None:
        text = "\n".join(
            [
                "## Completion Contract",
                "",
                "### Done when",
                "- something",
                "",
                "### Verify",
                "",
                "```json",
                "{",
                '  "session": "3",',
                '  "checks": [{"type": "file_exists", "path": "a"}]',
                "}",
                "```",
                "",
                "## Handoff",
                "- **Status**: pending",
            ]
        )

        with self.assertRaisesRegex(plans_errors.PlanError, "expected '2'"):
            contracts.parse_completion_contract(text, session_id="2")

    def test_parse_completion_contract_requires_non_empty_checks_list(self) -> None:
        text = "\n".join(
            [
                "## Completion Contract",
                "",
                "### Done when",
                "- something",
                "",
                "### Verify",
                "",
                "```json",
                '{"checks": []}',
                "```",
                "",
                "## Handoff",
                "- **Status**: pending",
            ]
        )

        with self.assertRaisesRegex(plans_errors.PlanError, "non-empty list"):
            contracts.parse_completion_contract(text, session_id="1")

    def test_parse_completion_contract_rejects_unknown_check_type(self) -> None:
        text = "\n".join(
            [
                "## Completion Contract",
                "",
                "### Done when",
                "- something",
                "",
                "### Verify",
                "",
                "```json",
                '{"checks": [{"type": "shell", "argv": ["echo", "hi"]}]}',
                "```",
                "",
                "## Handoff",
                "- **Status**: pending",
            ]
        )

        with self.assertRaisesRegex(plans_errors.PlanError, "'type' must be one of"):
            contracts.parse_completion_contract(text, session_id="1")

    def test_parse_completion_contract_rejects_an_absence_gate(self) -> None:
        # An unknown key is dropped on the way to the executor, so an absence
        # flag on a presence check would run as its exact inverse.
        text = "\n".join(
            [
                "## Completion Contract",
                "",
                "### Done when",
                "- something",
                "",
                "### Verify",
                "",
                "```json",
                '{"checks": [{"type": "regex_in_file", "name": "no-todo", '
                '"path": "a.md", "pattern": "TODO", "expect_absent": true}]}',
                "```",
                "",
                "## Handoff",
                "- **Status**: pending",
            ]
        )

        with self.assertRaises(plans_errors.PlanError) as caught:
            contracts.parse_completion_contract(text, session_id="1")

        message = str(caught.exception)
        self.assertIn("contract check #1 'no-todo'", message)
        self.assertIn("'expect_absent'", message)
        self.assertIn(
            "regex_in_file asserts the pattern is PRESENT and has no absence semantics",
            message,
        )

    def test_parse_completion_contract_rejects_claimed_gate_provenance(self) -> None:
        # ``generated_gate`` says the runner rendered the command itself, which
        # is the whole basis for promoting that command's rejection as ASL
        # schema. A contract that could set it would be a session file
        # authenticating its own text.
        text = "\n".join(
            [
                "## Completion Contract",
                "",
                "### Done when",
                "- something",
                "",
                "### Verify",
                "",
                "```json",
                '{"checks": [{"type": "command", '
                '"name": "final-review-artifact-consistent", '
                '"argv": ["python3", "-c", "pass"], "generated_gate": true}]}',
                "```",
                "",
                "## Handoff",
                "- **Status**: pending",
            ]
        )

        with self.assertRaises(plans_errors.PlanError) as caught:
            contracts.parse_completion_contract(text, session_id="1")

        self.assertIn("'generated_gate'", str(caught.exception))

    def test_allowed_check_keys_match_what_check_payload_emits(self) -> None:
        # The allowlist is the fence a fail-closed parser stands behind, so it
        # has to be exactly the round-trip surface and nothing narrower.
        checks = (
            contracts.CommandCheck(
                name="c1",
                argv=("python3", "-V"),
                timeout_seconds=10.0,
                cwd="sub",
                baseline_expectation="fail",
                on_failure_of=("gate",),
                repo="SVC",
                review_replay=True,
            ),
            contracts.FileExistsCheck(
                name="f1",
                path="README.md",
                baseline_expectation="pass",
                on_failure_of=("gate",),
                repo="SVC",
                review_replay=True,
            ),
            contracts.RegexInFileCheck(
                name="r1",
                path="main.py",
                pattern="main",
                baseline_expectation="pass",
                on_failure_of=("gate",),
                repo="SVC",
                review_replay=True,
            ),
        )
        for check in checks:
            with self.subTest(kind=check.kind):
                self.assertEqual(
                    set(contracts.check_payload(check)),
                    set(contracts._ALLOWED_CHECK_KEYS[check.kind]),
                )
