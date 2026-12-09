"""`asl contract-teeth`: a Verify recipe must fail without its session's work."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from agent_session_loop import (
    cli,
    contract_teeth_cli,
    contract_teeth_ranges,
    state,
    state_locks,
)
from agent_session_loop.events import Event, append_event
from tests.support import (
    _contract_block,
    git_stdout,
    init_git_repo,
    init_multi_repo_workspace,
    write_multi_repo_plan,
    write_plan,
)

FEATURE_CHECK = (
    '{"type": "command", "name": "feature", '
    '"argv": ["grep", "-q", "feature", "app.txt"]}'
)
NOOP_CHECK = '{"type": "command", "name": "noop", "argv": ["true"]}'


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _commit_file(repo: Path, name: str, text: str, message: str) -> str:
    path = repo / name
    path.write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-q",
        "-m",
        message,
    )
    return git_stdout(repo, "rev-parse", "HEAD")


def _commit_event(
    session: str, before: str, after: str, *, run_id: str, alias: str | None = None
) -> Event:
    return Event(
        name="commit_finished",
        payload={
            "session_id": session,
            "run_id": run_id,
            "success": True,
            "head_before": before,
            "head_after": after,
            "repository_alias": alias,
        },
    )


def _turn_event(
    session: str, changed: dict[str, tuple[str, str]], *, run_id: str
) -> Event:
    """A ``turn_finished`` whose write guard saw each key's HEAD move."""
    return Event(
        name="turn_finished",
        payload={
            "session_id": session,
            "run_id": run_id,
            "workspace_write_guard": {
                "changed": {
                    key: {"head_before": before, "head_after": after}
                    for key, (before, after) in changed.items()
                }
            },
        },
    )


class _TeethCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state_dir = self.root / "state"
        self.plan_dir = self.root / "plan"

    def run_cli(self, *argv: str) -> tuple[int, dict[str, Any]]:
        stdout = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            code = cli.main(
                [
                    "contract-teeth",
                    str(self.plan_dir),
                    "--state-dir",
                    str(self.state_dir),
                    "--json",
                    *argv,
                ]
            )
        return code, json.loads(stdout.getvalue())

    def legacy_repo(self) -> tuple[Path, str, str]:
        """A repository whose second commit is the session's work."""
        repo = self.root / "repo"
        init_git_repo(repo)
        base = _commit_file(repo, "app.txt", "empty\n", "base")
        after = _commit_file(repo, "app.txt", "feature\n", "session 1")
        return repo, base, after

    def record(self, *events: Event) -> None:
        events_path = state.plan_state_dir(self.plan_dir, self.state_dir)
        events_path.mkdir(parents=True, exist_ok=True)
        for event in events:
            append_event(events_path / "events.jsonl", event)


class ContractTeethVerdictTests(_TeethCase):
    def test_a_recipe_that_needs_the_work_bites(self) -> None:
        repo, base, _after = self.legacy_repo()
        write_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id={"1": _contract_block(f"{FEATURE_CHECK}, {NOOP_CHECK}")},
        )

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", base
        )

        self.assertEqual(0, code, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual("bites", payload["verdict"])
        session = payload["sessions"][0]
        self.assertEqual(["feature"], session["biting_gates"])
        teeth = {gate["name"]: gate["teeth"] for gate in session["gates"]}
        self.assertEqual({"feature": "bites", "noop": "blunt"}, teeth)
        self.assertEqual("explicit", session["ranges"][0]["before_source"])
        self.assertEqual("unchanged", session["ranges"][0]["after_source"])

    def test_a_recipe_that_passes_either_way_is_toothless(self) -> None:
        repo, base, _after = self.legacy_repo()
        write_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id={"1": _contract_block(NOOP_CHECK)},
        )

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", base
        )

        self.assertEqual(1, code)
        self.assertFalse(payload["ok"])
        self.assertEqual("toothless", payload["reason"])
        self.assertTrue(payload["sessions"][0]["before_passed"])
        self.assertIn("add a check", payload["sessions"][0]["notes"][0])

    def test_a_recipe_that_needs_untracked_setup_is_inconclusive(self) -> None:
        repo, base, _after = self.legacy_repo()
        (repo / "setup.marker").write_text("", encoding="utf-8")
        check = '{"type": "file_exists", "name": "setup", "path": "setup.marker"}'
        write_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id={"1": _contract_block(f"{FEATURE_CHECK}, {check}")},
        )

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", base
        )

        self.assertEqual(1, code)
        self.assertEqual("inconclusive", payload["reason"])
        session = payload["sessions"][0]
        self.assertFalse(session["after_passed"])
        self.assertIsNone(session["before_passed"])
        teeth = {gate["name"]: gate["teeth"] for gate in session["gates"]}
        self.assertEqual("unproven", teeth["setup"])

    def test_the_operators_checkout_is_left_alone(self) -> None:
        repo, base, after = self.legacy_repo()
        (repo / "wip.txt").write_text("uncommitted\n", encoding="utf-8")
        write_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id={"1": _contract_block(FEATURE_CHECK)},
        )

        code, _payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", base
        )

        self.assertEqual(0, code)
        self.assertEqual(after, git_stdout(repo, "rev-parse", "HEAD"))
        self.assertEqual("?? wip.txt", git_stdout(repo, "status", "--porcelain"))
        worktrees = git_stdout(repo, "worktree", "list", "--porcelain")
        self.assertEqual(1, worktrees.count("worktree "))

    def test_cleanup_preserves_an_offline_worktree(self) -> None:
        repo, base, _after = self.legacy_repo()
        other = self.root / "other"
        _git(repo, "worktree", "add", "--detach", str(other))
        (other / "wip.txt").write_text("staged\n", encoding="utf-8")
        _git(other, "add", "wip.txt")
        offline = other.rename(self.root / "offline")
        write_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id={"1": _contract_block(FEATURE_CHECK)},
        )

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", base
        )

        self.assertEqual(0, code, payload)
        offline.rename(other)
        self.assertEqual("A  wip.txt", git_stdout(other, "status", "--porcelain"))

    def test_kept_worktrees_are_reported_and_left_in_place(self) -> None:
        repo, base, _after = self.legacy_repo()
        write_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id={"1": _contract_block(FEATURE_CHECK)},
        )

        code, payload = self.run_cli(
            "--session", "1", "--cwd", str(repo), "--base", base, "--keep-worktrees"
        )

        self.assertEqual(0, code)
        scratch = Path(payload["sessions"][0]["scratch_dir"])
        self.addCleanup(_git, repo, "worktree", "prune")
        self.addCleanup(subprocess.run, ["rm", "-rf", str(scratch)], check=False)
        self.assertEqual(
            "empty\n", (scratch / "before" / "app.txt").read_text(encoding="utf-8")
        )
        self.assertEqual(
            "feature\n", (scratch / "after" / "app.txt").read_text(encoding="utf-8")
        )


class ContractTeethRecordedRangeTests(_TeethCase):
    def test_the_sweep_reads_ranges_from_run_history(self) -> None:
        repo, base, after = self.legacy_repo()
        write_plan(
            self.plan_dir,
            ("complete", "pending"),
            contracts_by_id={
                "1": _contract_block(FEATURE_CHECK),
                "2": _contract_block(NOOP_CHECK, session="2"),
            },
        )
        self.record(_commit_event("1", base, after, run_id="run-a"))

        code, payload = self.run_cli("--cwd", str(repo))

        self.assertEqual(0, code, payload)
        [session] = payload["sessions"]
        self.assertEqual("1", session["session"])
        self.assertEqual("bites", session["verdict"])
        self.assertEqual(
            {
                "before": base,
                "after": after,
                "before_source": "recorded",
                "after_source": "recorded",
                "run_id": "run-a",
            },
            {
                key: session["ranges"][0][key]
                for key in (
                    "before",
                    "after",
                    "before_source",
                    "after_source",
                    "run_id",
                )
            },
        )
        self.assertEqual(
            [{"session": "2", "reason": "no-recorded-range"}],
            [
                {"session": entry["session"], "reason": entry["reason"]}
                for entry in payload["skipped"]
            ],
        )

    def test_commits_the_worker_made_itself_are_read_from_turn_evidence(
        self,
    ) -> None:
        repo, base, after = self.legacy_repo()
        write_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id={"1": _contract_block(FEATURE_CHECK)},
        )
        self.record(_turn_event("1", {".": (base, after)}, run_id="run-w"))

        code, payload = self.run_cli("--session", "1", "--cwd", str(repo))

        self.assertEqual(0, code, payload)
        entry = payload["sessions"][0]["ranges"][0]
        self.assertEqual(
            (base, after, "run-w"), (entry["before"], entry["after"], entry["run_id"])
        )

    def test_worker_and_runner_commits_join_into_one_range(self) -> None:
        records = [
            _turn_event("1", {".": ("w0", "w1")}, run_id="r").to_dict(),
            _commit_event("1", "w1", "c1", run_id="r").to_dict(),
            _turn_event(
                "1", {"SVC::worktree::/tmp/x": ("l0", "l1")}, run_id="r"
            ).to_dict(),
        ]

        self.assertEqual(
            ("r", {None: ("w0", "c1")}),
            contract_teeth_ranges.recorded_session_ranges(records, "1"),
        )

    def test_the_latest_run_wins_and_spans_all_its_commits(self) -> None:
        records = [
            _commit_event("1", "a0", "a1", run_id="old").to_dict(),
            _commit_event("2", "x0", "x1", run_id="new").to_dict(),
            _commit_event("1", "b0", "b1", run_id="new").to_dict(),
            _commit_event("1", "b1", "b2", run_id="new").to_dict(),
            {
                "name": "commit_finished",
                "payload": {"session_id": "1", "success": False},
            },
        ]

        run_id, ranges = contract_teeth_ranges.recorded_session_ranges(records, "1")

        self.assertEqual("new", run_id)
        self.assertEqual({None: ("b0", "b2")}, ranges)

    def test_failed_and_no_op_commits_are_ignored(self) -> None:
        records = [
            _commit_event("1", "a0", "a0", run_id="r").to_dict(),
            {
                "name": "commit_finished",
                "payload": {
                    "session_id": "1",
                    "success": False,
                    "head_before": "a0",
                    "head_after": "a1",
                },
            },
        ]

        self.assertEqual(
            (None, {}), contract_teeth_ranges.recorded_session_ranges(records, "1")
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
