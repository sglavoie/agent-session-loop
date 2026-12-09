"""`asl contract-teeth`: workspace binding, refusals and parser wiring.

Split from tests/test_asl_contract_teeth.py."""

from __future__ import annotations

import unittest
from pathlib import Path

from agent_session_loop import (
    cli,
    contract_teeth_cli,
    state_locks,
)
from tests.asl_contract_teeth_support import (
    FEATURE_CHECK,
    _commit_event,
    _commit_file,
    _TeethCase,
)
from tests.support import (
    _contract_block,
    git_stdout,
    init_multi_repo_workspace,
    write_multi_repo_plan,
    write_plan,
)


class ContractTeethWorkspaceTests(_TeethCase):
    def test_a_registered_plan_rebuilds_its_workspace_in_scratch(self) -> None:
        workspace = self.root / "workspace"
        repositories = init_multi_repo_workspace(workspace)
        svc = repositories["SVC"]
        base = _commit_file(svc, "app.txt", "empty\n", "base")
        after = _commit_file(svc, "app.txt", "feature\n", "session 1")
        check = (
            '{"type": "command", "name": "feature", "repo": "SVC", '
            '"argv": ["grep", "-q", "feature", "app.txt"]}'
        )
        write_multi_repo_plan(
            self.plan_dir, ("complete",), contracts_by_id={"1": _contract_block(check)}
        )
        self.record(_commit_event("1", base, after, run_id="r", alias="SVC"))

        code, payload = self.run_cli("--session", "1", "--cwd", str(workspace))

        self.assertEqual(0, code, payload)
        ranges = {entry["repo"]: entry for entry in payload["sessions"][0]["ranges"]}
        self.assertTrue(ranges["SVC"]["changed"])
        self.assertFalse(ranges["OAK"]["changed"])
        self.assertEqual("unchanged", ranges["OAK"]["before_source"])
        for repository in repositories.values():
            listing = git_stdout(repository, "worktree", "list", "--porcelain")
            self.assertEqual(1, listing.count("worktree "))

    def test_a_registered_plan_needs_alias_qualified_overrides(self) -> None:
        workspace = self.root / "workspace"
        init_multi_repo_workspace(workspace)
        write_multi_repo_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id={
                "1": _contract_block(
                    '{"type": "command", "name": "c", "repo": "SVC", "argv": ["true"]}'
                )
            },
        )

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(workspace), "--base", "HEAD~1"
        )

        self.assertEqual(1, code)
        self.assertEqual("input-error", payload["reason"])
        self.assertIn("ALIAS=REV", payload["error"])


class ContractTeethRefusalTests(_TeethCase):
    def _plan(self) -> Path:
        repo, _base, _after = self.legacy_repo()
        write_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id={"1": _contract_block(FEATURE_CHECK)},
        )
        return repo

    def test_a_plan_with_a_live_run_is_refused(self) -> None:
        repo = self._plan()
        state_locks.acquire_lock(self.plan_dir, self.state_dir)
        self.addCleanup(state_locks.release_lock, self.plan_dir, self.state_dir)

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", "HEAD~1"
        )

        self.assertEqual(1, code)
        self.assertEqual("run-active", payload["reason"])
        worktrees = git_stdout(repo, "worktree", "list", "--porcelain")
        self.assertEqual(1, worktrees.count("worktree "))

    def test_a_session_without_history_or_base_is_refused(self) -> None:
        repo = self._plan()

        code, payload = self.run_cli("--session", "1", "--cwd", str(repo))

        self.assertEqual(1, code)
        self.assertEqual("no-recorded-range", payload["reason"])
        self.assertIn("--base", payload["error"])

    def test_an_empty_range_is_refused(self) -> None:
        repo = self._plan()

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", "HEAD"
        )

        self.assertEqual(1, code)
        self.assertEqual("empty-range", payload["reason"])

    def test_an_unknown_revision_is_refused(self) -> None:
        repo = self._plan()

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", "no-such-rev"
        )

        self.assertEqual(1, code)
        self.assertEqual("invalid-revision", payload["reason"])

    def test_overrides_need_a_named_session(self) -> None:
        repo = self._plan()

        code, payload = self.run_cli("--cwd", str(repo), "--base", "HEAD~1")

        self.assertEqual(1, code)
        self.assertEqual("input-error", payload["reason"])
        self.assertIn("--session", payload["error"])

    def test_a_single_repository_plan_refuses_an_alias(self) -> None:
        repo = self._plan()

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", "SVC=HEAD~1"
        )

        self.assertEqual(1, code)
        self.assertEqual("input-error", payload["reason"])

    def test_a_session_without_a_contract_is_refused(self) -> None:
        repo, base, _after = self.legacy_repo()
        write_plan(self.plan_dir, ("complete",))

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", base
        )

        self.assertEqual(1, code)
        self.assertEqual("no-contract", payload["reason"])

    def test_an_unknown_session_is_refused(self) -> None:
        repo = self._plan()

        code, payload = self.run_cli("--session", "9", "--cwd", str(repo))

        self.assertEqual(1, code)
        self.assertEqual("invalid-session", payload["reason"])

    def test_a_cwd_outside_git_is_refused(self) -> None:
        self._plan()
        outside = self.root / "not-git"
        outside.mkdir()

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(outside), "--base", "HEAD~1"
        )

        self.assertEqual(1, code)
        self.assertEqual("cwd-error", payload["reason"])


class ContractTeethParserTests(unittest.TestCase):
    def test_parser_wiring(self) -> None:
        args = cli.build_parser().parse_args(
            ["contract-teeth", "/plan", "--base", "abc", "--after", "def"]
        )

        self.assertIs(
            contract_teeth_cli.contract_teeth_from_args, cli.resolve_handler(args)
        )
        self.assertEqual("/plan", args.plan_dir)
        self.assertIsNone(args.session)
        self.assertEqual(["abc"], args.base)
        self.assertEqual(["def"], args.after)
        self.assertEqual(".", args.cwd)
        self.assertFalse(args.keep_worktrees)


if __name__ == "__main__":
    unittest.main()
