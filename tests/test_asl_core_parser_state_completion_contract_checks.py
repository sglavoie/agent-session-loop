"""Completion contract check-type validation.

Split from tests/test_asl_core_parser_state_completion_contract.py."""

from __future__ import annotations

from agent_session_loop import (
    authoring_render,
    contracts,
    plans_errors,
    plans_session_ids,
)
from tests.asl_core_completion_contract_support import _contract_text
from tests.asl_core_support import ParserAndStateTestsBase


class ParserAndStateTests(ParserAndStateTestsBase):
    def test_parse_completion_contract_validates_command_argv_and_timeout(
        self,
    ) -> None:
        cases = (
            (
                "empty argv",
                '{"checks": [{"type": "command", "argv": []}]}',
                "non-empty list",
            ),
            (
                "non-string argv element",
                '{"checks": [{"type": "command", "argv": ["py", 3]}]}',
                "non-empty string",
            ),
            (
                "zero timeout",
                '{"checks": [{"type": "command", "argv": ["x"], '
                '"timeout_seconds": 0}]}',
                "positive number",
            ),
            (
                "negative timeout",
                '{"checks": [{"type": "command", "argv": ["x"], '
                '"timeout_seconds": -1}]}',
                "positive number",
            ),
            (
                "timeout too large",
                '{"checks": [{"type": "command", "argv": ["x"], '
                '"timeout_seconds": 99999}]}',
                "<=",
            ),
            (
                "non-numeric timeout",
                '{"checks": [{"type": "command", "argv": ["x"], '
                '"timeout_seconds": "fast"}]}',
                "positive number",
            ),
            (
                "boolean timeout",
                '{"checks": [{"type": "command", "argv": ["x"], '
                '"timeout_seconds": true}]}',
                "positive number",
            ),
        )

        for label, json_block, pattern in cases:
            with self.subTest(label=label):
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
                        json_block,
                        "```",
                        "",
                        "## Handoff",
                        "- **Status**: pending",
                    ]
                )
                with self.assertRaisesRegex(plans_errors.PlanError, pattern):
                    contracts.parse_completion_contract(text, session_id="1")

    def test_parse_completion_contract_command_check_defaults_and_cwd(self) -> None:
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
                '  "checks": [{',
                '    "type": "command",',
                '    "argv": ["python3", "-V"],',
                '    "cwd": "subdir"',
                "  }]",
                "}",
                "```",
                "",
                "## Handoff",
                "- **Status**: pending",
            ]
        )

        contract = contracts.parse_completion_contract(text, session_id="1")

        check = contract.verify.checks[0]
        self.assertEqual(
            contracts.DEFAULT_COMMAND_TIMEOUT_SECONDS, check.timeout_seconds
        )
        self.assertEqual("subdir", check.cwd)
        self.assertFalse(check.review_replay)

    def test_completion_contract_review_replay_is_explicit_and_round_trips(
        self,
    ) -> None:
        recipe = contracts._parse_verify_payload(
            {
                "checks": [
                    {
                        "type": "command",
                        "name": "durable-command",
                        "argv": ["python3", "-V"],
                        "review_replay": True,
                    },
                    {
                        "type": "file_exists",
                        "name": "session-local-file",
                        "path": "scratch.txt",
                    },
                    {
                        "type": "regex_in_file",
                        "name": "durable-regex",
                        "path": "README.md",
                        "pattern": "ready",
                        "review_replay": True,
                    },
                ]
            },
            session_id=plans_session_ids.parse_session_id("1"),
        )
        contract = contracts.CompletionContract(
            session_id=plans_session_ids.parse_session_id("1"),
            done_when=("done",),
            verify=recipe,
        )

        rendered = authoring_render.render_completion_contract(contract)
        reparsed = contracts.parse_completion_contract(rendered, session_id="1")

        self.assertEqual(
            [True, False, True],
            [check.review_replay for check in reparsed.verify.checks],
        )
        self.assertEqual(2, rendered.count('"review_replay": true'))

    def test_completion_contract_rejects_invalid_review_replay(self) -> None:
        with self.assertRaisesRegex(plans_errors.PlanError, "review_replay.*boolean"):
            contracts._parse_verify_payload(
                {
                    "checks": [
                        {
                            "type": "file_exists",
                            "path": "README.md",
                            "review_replay": "yes",
                        }
                    ]
                },
                session_id=plans_session_ids.parse_session_id("1"),
            )

    def test_completion_contract_rejects_review_replay_on_diagnostic(self) -> None:
        with self.assertRaisesRegex(
            plans_errors.PlanError, "diagnostic.*on_failure_of"
        ):
            contracts._parse_verify_payload(
                {
                    "checks": [
                        {
                            "type": "command",
                            "name": "gate",
                            "argv": ["true"],
                        },
                        {
                            "type": "command",
                            "name": "diagnostic",
                            "argv": ["false"],
                            "on_failure_of": ["gate"],
                            "review_replay": True,
                        },
                    ]
                },
                session_id=plans_session_ids.parse_session_id("1"),
            )

    def test_parse_completion_contract_validates_file_exists_check(self) -> None:
        cases = (
            (
                "missing path",
                '{"checks": [{"type": "file_exists"}]}',
                "non-empty string",
            ),
            (
                "non-string path",
                '{"checks": [{"type": "file_exists", "path": 42}]}',
                "non-empty string",
            ),
            (
                "empty path",
                '{"checks": [{"type": "file_exists", "path": ""}]}',
                "non-empty string",
            ),
        )

        for label, json_block, pattern in cases:
            with self.subTest(label=label):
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
                        json_block,
                        "```",
                        "",
                        "## Handoff",
                        "- **Status**: pending",
                    ]
                )
                with self.assertRaisesRegex(plans_errors.PlanError, pattern):
                    contracts.parse_completion_contract(text, session_id="1")

    def test_parse_completion_contract_validates_regex_in_file_check(self) -> None:
        cases = (
            (
                "missing path",
                '{"checks": [{"type": "regex_in_file", "pattern": "x"}]}',
                "'path'",
            ),
            (
                "missing pattern",
                '{"checks": [{"type": "regex_in_file", "path": "a"}]}',
                "'pattern'",
            ),
            (
                "invalid regex",
                '{"checks": [{"type": "regex_in_file", "path": "a", "pattern": "("}]}',
                "not a valid regex",
            ),
        )

        for label, json_block, pattern in cases:
            with self.subTest(label=label):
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
                        json_block,
                        "```",
                        "",
                        "## Handoff",
                        "- **Status**: pending",
                    ]
                )
                with self.assertRaisesRegex(plans_errors.PlanError, pattern):
                    contracts.parse_completion_contract(text, session_id="1")

    def test_parse_completion_contract_refuses_an_unhashable_check_type(
        self,
    ) -> None:
        # A list or object 'type' cannot be looked up in the parser table; it
        # is a malformed contract, never a TypeError traceback.
        for raw_type in ('["command"]', '{"t": 1}'):
            with self.subTest(raw_type=raw_type):
                text = _contract_text(
                    '{"checks": [{"type": ' + raw_type + ', "path": "a"}]}'
                )
                with self.assertRaisesRegex(
                    plans_errors.PlanError, "'type' must be one of"
                ):
                    contracts.parse_completion_contract(text, session_id="1")

    def test_parse_completion_contract_bounds_an_integer_too_large_for_float(
        self,
    ) -> None:
        text = _contract_text(
            '{"checks": [{"type": "command", "argv": ["true"], '
            '"timeout_seconds": ' + "9" * 400 + "}]}"
        )
        with self.assertRaisesRegex(plans_errors.PlanError, "must be <= 3600"):
            contracts.parse_completion_contract(text, session_id="1")

    def test_parse_completion_contract_accepts_tilde_and_longer_fences(
        self,
    ) -> None:
        block = '{"checks": [{"type": "file_exists", "path": "a"}]}'
        for fence in ("~~~", "````", "~~~~~"):
            with self.subTest(fence=fence):
                contract = contracts.parse_completion_contract(
                    _contract_text(block, fence=fence), session_id="1"
                )
                assert contract is not None
                self.assertEqual("a", contract.verify.checks[0].path)

    def test_parse_completion_contract_keeps_a_shorter_inner_fence_as_content(
        self,
    ) -> None:
        # A ``` line inside a ```` block is content, so the block runs on to
        # the matching closer instead of ending early on invalid JSON.
        text = _contract_text("```", fence="````")
        with self.assertRaisesRegex(plans_errors.PlanError, "Verify JSON is invalid"):
            contracts.parse_completion_contract(text, session_id="1")
