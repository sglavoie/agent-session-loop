"""`asl contract-teeth`: a Verify recipe must fail without its session's work."""

from __future__ import annotations

import subprocess
from pathlib import Path

from agent_session_loop import (
    contract_teeth_ranges,
)
from tests.asl_contract_teeth_support import (
    FEATURE_CHECK,
    NOOP_CHECK,
    _commit_event,
    _git,
    _TeethCase,
    _turn_event,
)
from tests.support import (
    _contract_block,
    git_stdout,
    write_plan,
)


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
