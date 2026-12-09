"""Contract payload round trip and `asl contract-check` tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    agent_mux_contract,
    cli,
    contracts,
    plans_files,
    plans_session_ids,
    verification_contract_check,
)
from tests.asl_verification_contract_check_cli_support import ContractCheckCliBase
from tests.support import (
    DEFAULT_MULTI_REPO_SPECS,
    _contract_block,
    init_multi_repo_workspace,
    write_multi_repo_plan,
    write_plan,
)


class ContractPayloadRoundTripTests(unittest.TestCase):
    """`contracts.check_payload` is the inverse of check parsing."""

    def round_trip(self, payload: dict[str, Any]) -> dict[str, Any]:
        parsed = contracts._parse_check(
            payload, index=0, session_id=plans_session_ids.parse_session_id("1")
        )
        return contracts.check_payload(parsed)

    def test_a_command_check_round_trips(self) -> None:
        payload = {
            "type": "command",
            "name": "suite",
            "argv": ["just", "test-all"],
            "timeout_seconds": 900.0,
            "cwd": "sub",
            "baseline_expectation": "fail",
            "on_failure_of": ["lint"],
        }

        self.assertEqual(payload, self.round_trip(payload))

    def test_a_regex_check_round_trips(self) -> None:
        payload = {
            "type": "regex_in_file",
            "name": "documented",
            "path": "docs/agent-session-loop.md",
            "pattern": "broad:",
        }

        self.assertEqual(payload, self.round_trip(payload))

    def test_defaulted_fields_are_not_re_emitted(self) -> None:
        # A payload that omits a field parses to its default, and re-emitting
        # that default would make an unchanged check look edited.
        emitted = self.round_trip(
            {"type": "file_exists", "name": "readme", "path": "README.md"}
        )

        self.assertEqual(
            {"type": "file_exists", "name": "readme", "path": "README.md"}, emitted
        )


class ContractCheckCliTests(ContractCheckCliBase):
    """`asl contract-check` static per-check contract diagnosis."""

    def test_parser_wiring(self) -> None:
        args = cli.build_parser().parse_args(
            ["contract-check", "/plan", "--session", "2"]
        )
        self.assertIs(
            verification_contract_check.contract_check_from_args,
            cli.resolve_handler(args),
        )
        self.assertEqual("/plan", args.plan_dir)
        self.assertEqual("2", args.session)
        self.assertEqual(".", args.cwd)
        self.assertFalse(args.json)
        self.assertFalse(args.agent_mux)
        self.assertIsNone(args.state_dir)

    def _ok_plan(self, tmp_dir: Path) -> tuple[Path, Path]:
        plan_dir = tmp_dir / "plan"
        repo_root = tmp_dir / "repo"
        repo_root.mkdir()
        contract = _contract_block('{"type": "command", "name": "c", "argv": ["true"]}')
        write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})
        return plan_dir, repo_root

    def test_agent_mux_block_is_absent_unless_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir, repo_root = self._ok_plan(Path(tmp))

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(0, code)
            self.assertNotIn("agent_mux", payload)

    def test_agent_mux_block_reports_the_contract_set(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir, repo_root = self._ok_plan(tmp_dir)
            state_dir = tmp_dir / "state"

            code, payload = self._run(
                plan_dir,
                repo_root,
                "--agent-mux",
                "--state-dir",
                str(state_dir),
            )

            self.assertEqual(0, code)
            self.assertEqual("ok", payload["reason"])
            block = payload["agent_mux"]
            self.assertEqual(
                agent_mux_contract.contract_set_id(), block["contract_set_id"]
            )
            self.assertEqual(agent_mux_contract.corpus_digest(), block["corpus_digest"])
            # The state root is reported canonicalized, the same way every
            # other ASL surface resolves `--state-dir`.
            self.assertEqual(
                str(plans_files.canonicalize_path(state_dir)), block["state_root"]
            )
            self.assertEqual(
                list(agent_mux_contract.COMPONENTS),
                [component["component"] for component in block["components"]],
            )
            self.assertEqual([], block["issues"])
            self.assertEqual([], block["fixtures"]["failures"])

    def test_an_unreadable_corpus_is_a_structured_error(self) -> None:
        # The corpus is checked-in data, so a missing one is an environment
        # failure with its own reason rather than a traceback or a silent pass.
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir, repo_root = self._ok_plan(Path(tmp))
            with mock.patch.object(
                agent_mux_contract,
                "check_corpus",
                side_effect=agent_mux_contract.ContractError("corpus is missing"),
            ):
                code, payload = self._run(plan_dir, repo_root, "--agent-mux")

            self.assertEqual(1, code)
            self.assertFalse(payload["ok"])
            self.assertEqual("contract-set-error", payload["reason"])
            self.assertIn("corpus is missing", payload["error"])

    def test_registered_checks_resolve_static_paths_by_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace_root = root / "workspace"
            specs = DEFAULT_MULTI_REPO_SPECS[:2]
            repositories = init_multi_repo_workspace(workspace_root, specs)
            (repositories["SVC"] / "only-svc.txt").write_text(
                "hello\n", encoding="utf-8"
            )
            plan_dir = root / "plan"
            contract = _contract_block(
                '{"type": "file_exists", "path": "only-svc.txt", '
                '"name": "selected", "repo": "SVC"}'
            )
            write_multi_repo_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={"1": contract},
                specs=specs,
            )

            code, payload = self._run(plan_dir, workspace_root)

            self.assertEqual(0, code)
            row = payload["checks"][0]
            self.assertEqual("SVC:only-svc.txt", row["qualified_path"])
            self.assertEqual(str(repositories["SVC"].resolve()), row["resolved_root"])

    def test_registered_symlink_escape_is_a_structured_check_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace_root = root / "workspace"
            specs = DEFAULT_MULTI_REPO_SPECS[:1]
            repositories = init_multi_repo_workspace(workspace_root, specs)
            outside = root / "outside"
            outside.mkdir()
            (outside / "target.txt").write_text("outside\n", encoding="utf-8")
            (repositories["SVC"] / "escape").symlink_to(
                outside, target_is_directory=True
            )
            plan_dir = root / "plan"
            contract = _contract_block(
                '{"type": "file_exists", "path": "escape/target.txt", '
                '"name": "escape", "repo": "SVC"}'
            )
            write_multi_repo_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={"1": contract},
                specs=specs,
            )

            code, payload = self._run(plan_dir, workspace_root)

            self.assertEqual(1, code)
            self.assertFalse(payload["ok"])
            self.assertEqual("contract-issues", payload["reason"])
            row = payload["checks"][0]
            self.assertEqual("schema-error", row["status"])
            self.assertEqual("repository-contract", row["reason"])
            self.assertEqual("escape", row["name"])
            self.assertEqual("SVC", row["repo"])
            self.assertIn("escapes repository SVC", row["detail"])

    def test_all_ok_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            (repo_root / "target.txt").write_text("hello\n", encoding="utf-8")
            contract = _contract_block(
                '{"type": "file_exists", "path": "target.txt", "name": "f"}, '
                '{"type": "command", "name": "c", "argv": ["true"]}'
            )
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(0, code)
            self.assertTrue(payload["ok"])
            self.assertEqual("ok", payload["reason"])
            self.assertEqual(0, payload["issue_count"])
            self.assertEqual({"ok"}, {row["status"] for row in payload["checks"]})
            self.assertEqual([None, None], [row["repo"] for row in payload["checks"]])

    def test_static_contract_row_reports_repository_alias(self) -> None:
        contract = contracts.CompletionContract(
            session_id=plans_session_ids.parse_session_id("1"),
            done_when=("done",),
            verify=contracts.VerifyRecipe(
                checks=(
                    contracts.CommandCheck(
                        name="c",
                        argv=("true",),
                        timeout_seconds=5,
                        repo="SVC",
                    ),
                )
            ),
        )
        with mock.patch.object(
            verification_contract_check,
            "read_completion_contract",
            return_value=contract,
        ):
            rows = verification_contract_check._contract_check_rows(
                "/plan", plans_session_ids.parse_session_id("1"), repo_root=Path(".")
            )

        self.assertEqual("SVC", rows[0]["repo"])
