"""Completion contract parsing.

Split from tests/test_asl_core.py."""

from __future__ import annotations

import json

from agent_session_loop import (
    contracts,
    plans_errors,
    plans_session_ids,
)
from agent_session_loop.workspaces import Repository, RepositoryRegistry
from tests.asl_core_support import ParserAndStateTestsBase


class ParserAndStateTests(ParserAndStateTestsBase):
    def test_parse_completion_contract_returns_none_when_section_absent(self) -> None:
        text = "\n".join(
            [
                "# Session 1: No contract",
                "",
                "Instructions.",
                "",
                "## Handoff",
                "",
                "- **Status**: pending",
                "",
            ]
        )

        self.assertIsNone(contracts.parse_completion_contract(text, session_id="1"))

    def test_parse_completion_contract_parses_done_when_bullets_and_recipe(
        self,
    ) -> None:
        text = "\n".join(
            [
                "# Session 2: Contract Parser",
                "",
                "Instructions.",
                "",
                "## Completion Contract",
                "",
                "### Done when",
                "- contracts.py exists",
                "- parser returns CompletionContract",
                "",
                "### Verify",
                "",
                "```json",
                "{",
                '  "session": "2",',
                '  "checks": [',
                "    {",
                '      "name": "module-exists",',
                '      "type": "file_exists",',
                '      "path": "agent_session_loop/contracts.py"',
                "    },",
                "    {",
                '      "type": "command",',
                '      "argv": ["python3", "-m", "unittest", "tests.t"],',
                '      "timeout_seconds": 30',
                "    },",
                "    {",
                '      "type": "regex_in_file",',
                '      "path": "agent_session_loop/contracts.py",',
                r'      "pattern": "^def parse_completion_contract"',
                "    }",
                "  ]",
                "}",
                "```",
                "",
                "## Handoff",
                "",
                "- **Status**: pending",
                "",
            ]
        )

        contract = contracts.parse_completion_contract(text, session_id=2)

        self.assertIsNotNone(contract)
        self.assertEqual("2", contract.session_id.value)
        self.assertEqual(
            ("contracts.py exists", "parser returns CompletionContract"),
            contract.done_when,
        )
        kinds = [check.kind for check in contract.verify.checks]
        self.assertEqual(["file_exists", "command", "regex_in_file"], kinds)
        file_check, command_check, regex_check = contract.verify.checks
        self.assertEqual("module-exists", file_check.name)
        self.assertEqual("agent_session_loop/contracts.py", file_check.path)
        self.assertEqual("check-2", command_check.name)
        self.assertEqual(("python3", "-m", "unittest", "tests.t"), command_check.argv)
        self.assertEqual(30.0, command_check.timeout_seconds)
        self.assertIsNone(command_check.cwd)
        self.assertEqual("check-3", regex_check.name)
        self.assertEqual("^def parse_completion_contract", regex_check.pattern)

    def test_repository_aware_contract_parses_every_check_kind(self) -> None:
        registry = RepositoryRegistry(
            (
                Repository("SVC", "svc", "https://example.com/svc.git"),
                Repository("OAK", "oak", "git@example.com:org/oak.git"),
            )
        )
        payload = {
            "checks": [
                {
                    "name": "command",
                    "type": "command",
                    "repo": "SVC",
                    "argv": ["python3", "-V"],
                    "cwd": "tools",
                },
                {
                    "name": "file",
                    "type": "file_exists",
                    "repo": "OAK",
                    "path": "README.md",
                },
                {
                    "name": "regex",
                    "type": "regex_in_file",
                    "repo": "SVC",
                    "path": "src/main.py",
                    "pattern": "main",
                },
            ]
        }
        text = (
            "## Completion Contract\n\n### Done when\n\n- done\n\n"
            "### Verify\n\n```json\n" + json.dumps(payload) + "\n```\n"
        )

        contract = contracts.parse_completion_contract(
            text, session_id="1", repository_registry=registry
        )

        self.assertEqual(
            ["SVC", "OAK", "SVC"],
            [check.repo for check in contract.verify.checks],
        )

    def test_repository_aware_contract_requires_known_repo_in_multi_registry(
        self,
    ) -> None:
        registry = RepositoryRegistry(
            (
                Repository("SVC", "svc", "https://example.com/svc.git"),
                Repository("OAK", "oak", "https://example.com/oak.git"),
            )
        )
        base = {
            "type": "file_exists",
            "path": "README.md",
        }
        for label, check, pattern in (
            ("missing", base, "repo.*required"),
            ("unknown", {**base, "repo": "OWL"}, "unknown repository alias"),
            ("malformed", {**base, "repo": "bad alias"}, "repo.*invalid"),
        ):
            with (
                self.subTest(label=label),
                self.assertRaisesRegex(plans_errors.PlanError, pattern),
            ):
                contracts._parse_verify_payload(
                    {"checks": [check]},
                    session_id=plans_session_ids.parse_session_id("1"),
                    repository_registry=registry,
                )

    def test_single_repository_contract_resolves_omitted_repo(self) -> None:
        registry = RepositoryRegistry(
            (Repository("SVC", "svc", "https://example.com/svc.git"),)
        )
        recipe = contracts._parse_verify_payload(
            {
                "checks": [
                    {"type": "file_exists", "path": "README.md"},
                    {"type": "command", "argv": ["true"]},
                ]
            },
            session_id=plans_session_ids.parse_session_id("1"),
            repository_registry=registry,
        )

        self.assertEqual(["SVC", "SVC"], [check.repo for check in recipe.checks])

    def test_repository_aware_contract_rejects_escaping_paths_and_cwds(self) -> None:
        registry = RepositoryRegistry(
            (Repository("SVC", "svc", "https://example.com/svc.git"),)
        )
        cases = (
            ({"type": "file_exists", "path": "/tmp/x"}, "path"),
            ({"type": "regex_in_file", "path": "../x", "pattern": "x"}, "path"),
            ({"type": "command", "argv": ["true"], "cwd": "a/../../b"}, "cwd"),
            ({"type": "command", "argv": ["true"], "cwd": "C:\\tmp"}, "cwd"),
        )
        for check, field in cases:
            with (
                self.subTest(check=check),
                self.assertRaisesRegex(plans_errors.PlanError, field + ".*beneath"),
            ):
                contracts._parse_verify_payload(
                    {"checks": [check]},
                    session_id=plans_session_ids.parse_session_id("1"),
                    repository_registry=registry,
                )

    def test_legacy_contract_keeps_absolute_paths_and_omitted_repo(self) -> None:
        recipe = contracts._parse_verify_payload(
            {
                "checks": [
                    {"type": "file_exists", "path": "/tmp/legacy"},
                    {"type": "command", "argv": ["true"], "cwd": "/tmp"},
                ]
            },
            session_id=plans_session_ids.parse_session_id("1"),
        )

        self.assertEqual([None, None], [check.repo for check in recipe.checks])

    def test_parse_completion_contract_requires_done_when_bullets(self) -> None:
        text = "\n".join(
            [
                "## Completion Contract",
                "",
                "### Done when",
                "",
                "### Verify",
                "",
                "```json",
                '{"checks": [{"type": "file_exists", "path": "a"}]}',
                "```",
                "",
                "## Handoff",
                "- **Status**: pending",
            ]
        )

        with self.assertRaisesRegex(plans_errors.PlanError, "Done when"):
            contracts.parse_completion_contract(text, session_id="1")
