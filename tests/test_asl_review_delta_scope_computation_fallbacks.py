"""Delta scope computation against recorded repair cycles."""

from __future__ import annotations

import subprocess
from unittest import mock

from agent_session_loop import (
    review_guard_git,
    review_session_body,
)
from tests.review_delta_scope_base import ReviewDeltaScopeBase

ASL_TEST_LANE = "integration"


class ReviewDeltaScopeFallbackTests(ReviewDeltaScopeBase):
    """Delta scope computation against recorded repair cycles."""

    def test_nested_cwd_keeps_repository_root_repairs_in_scope(self) -> None:
        self._commit("nested/base.py", "base\n")
        self._commit("root_staged.py", "base\n")
        base = self._commit("root.py", "base\n")
        self._record_repair_cycle(repo_head=base)
        self._git("config", "diff.relative", "true")
        (self.repo_root / "nested" / "base.py").write_text(
            "repaired\n", encoding="utf-8"
        )
        (self.repo_root / "root.py").write_text("repaired\n", encoding="utf-8")
        staged = self.repo_root / "root_staged.py"
        staged.write_text("repaired\n", encoding="utf-8")
        self._git("add", "root_staged.py")
        staged.write_text("base\n", encoding="utf-8")
        # Unpinned, both probes report only the nested subtree from that
        # directory, so this regression cannot pass vacuously.
        self.assertEqual(
            "base.py",
            self._git("-C", "nested", "diff", "--name-only", "--no-renames", base),
        )
        self.assertEqual(
            "",
            self._git(
                "-C",
                "nested",
                "diff",
                "--cached",
                "--name-only",
                "--no-renames",
                base,
            ),
        )

        delta, fallback_reason = self._compute(cwd=self.repo_root / "nested")

        self.assertIsNone(fallback_reason)
        assert delta is not None
        self.assertEqual(
            ["nested/base.py", "root.py", "root_staged.py"],
            delta["changed_files"],
        )
        # The rendered commands must reach as far as that list does, run the
        # way a reviewer in the same nested directory would run them.
        commands = self._scope_diff_commands(self._scope_section(delta))
        self.assertEqual(2, len(commands))
        patches = [
            self._git("-C", "nested", *command.split()[1:]) for command in commands
        ]
        self.assertIn("root.py", patches[0])
        self.assertIn("root_staged.py", patches[1])

    def test_repair_to_an_index_flagged_file_stays_in_scope(self) -> None:
        for flag, rel in (
            ("--assume-unchanged", "src/assumed.py"),
            ("--skip-worktree", "src/skipped.py"),
        ):
            with self.subTest(flag=flag):
                base = self._commit(rel, "base\n")
                self._git("update-index", flag, rel)
                self._record_repair_cycle(repo_head=base)
                # The repair edits the flagged file, which git reports in no
                # diff at all.
                (self.repo_root / rel).write_text("repaired\n", encoding="utf-8")
                self.assertEqual(
                    "", self._git("diff", "--name-only", "--no-renames", base)
                )
                self.assertEqual("", self._git("diff", "--cached", "--name-only", base))

                delta, fallback_reason = self._compute()

                self.assertIsNone(fallback_reason)
                assert delta is not None
                self.assertEqual(review_session_body.REVIEW_SCOPE_DELTA, delta["mode"])
                self.assertIn(rel, delta["changed_files"])
                self.assertIn(rel, self._scope_section(delta))

    def test_repo_state_carries_an_index_flagged_path_into_the_next_scope(
        self,
    ) -> None:
        head = self._git("rev-parse", "HEAD")
        self._git("update-index", "--skip-worktree", "README.md")

        state = self._repo_state()

        # No diff can prove the flagged entry matches HEAD, so the reviewed
        # tree is recorded as dirty at that path and the next rereview keeps it.
        self.assertEqual(
            {
                "head": head,
                "worktree_dirty": True,
                "dirty_paths": ["README.md"],
            },
            state,
        )

    def test_dirty_baseline_without_path_evidence_is_full_scope(self) -> None:
        base = self._commit("src/base.py", "base\n")
        self._record_repair_cycle(repo_head=base, worktree_dirty=True, dirty_paths=None)
        self._commit("src/repair.py", "repaired\n")

        delta, fallback_reason = self._compute()

        self.assertEqual("dirty-base-evidence-missing", fallback_reason)
        assert delta is not None
        self.assertEqual(review_session_body.REVIEW_SCOPE_FULL, delta["mode"])
        self.assertNotIn("src/", self._scope_section(delta))

    def test_cycle_with_unknown_dirtiness_is_full_scope(self) -> None:
        base = self._commit("src/base.py", "base\n")
        # A cycle recorded before dirty-path evidence existed.
        self._record_repair_cycle(repo_head=base, worktree_dirty=None, dirty_paths=None)
        self._commit("src/repair.py", "repaired\n")

        delta, fallback_reason = self._compute()

        self.assertEqual("dirty-base-evidence-missing", fallback_reason)
        assert delta is not None
        self.assertEqual(review_session_body.REVIEW_SCOPE_FULL, delta["mode"])

    def test_cycle_without_recorded_base_falls_back_to_full_scope(
        self,
    ) -> None:
        self._record_repair_cycle()
        self._record_repair_progress("src/repair.py")

        delta, fallback_reason = self._compute()

        self.assertEqual("no-recorded-base", fallback_reason)
        assert delta is not None
        self.assertEqual(review_session_body.REVIEW_SCOPE_FULL, delta["mode"])
        self.assertNotIn("base_sha", delta)
        self.assertEqual([self.finding], delta["prior_findings"])
        self.assertNotIn("src/", self._scope_section(delta))

    def test_unknown_base_commit_falls_back_to_full_scope(self) -> None:
        self._record_repair_cycle(repo_head="0" * 40)
        self._record_repair_progress("src/repair.py")

        delta, fallback_reason = self._compute()

        self.assertEqual("base-unresolvable", fallback_reason)
        assert delta is not None
        self.assertEqual(review_session_body.REVIEW_SCOPE_FULL, delta["mode"])
        self.assertNotIn("src/", self._scope_section(delta))

    def test_rewritten_history_falls_back_to_full_scope(self) -> None:
        keep = self._git("rev-parse", "HEAD")
        dropped = self._commit("src/dropped.py", "dropped\n")
        self._record_repair_cycle(repo_head=dropped)
        # A rebase/reset moves the recorded base off the current history while
        # the commit object itself still resolves.
        self._git("reset", "--hard", keep)
        self._commit("src/repair.py", "repaired\n")
        self._record_repair_progress("src/dropped.py")

        delta, fallback_reason = self._compute()

        self.assertEqual("base-not-ancestor", fallback_reason)
        assert delta is not None
        self.assertEqual(review_session_body.REVIEW_SCOPE_FULL, delta["mode"])
        # The reviewer is given no file list at all, so neither the handoff's
        # stale path nor the file the repair really changed can be excluded.
        scope = self._scope_section(delta)
        self.assertIn("this scope is not narrowed", scope)
        self.assertNotIn("src/", scope)

    def test_failed_git_probes_fall_back_to_full_scope(self) -> None:
        base = self._commit("src/base.py", "base\n")
        self._record_repair_cycle(repo_head=base)
        self._commit("src/repair.py", "repaired\n")
        real_run_git = review_guard_git._run_git

        for prefix, reason in (
            (("diff", "--name-only"), "base-diff-failed"),
            (("diff", "--cached"), "index-diff-failed"),
            (("ls-files", "--others"), "untracked-scan-failed"),
            (("ls-files", "-v"), "index-flags-scan-failed"),
        ):
            with self.subTest(command=prefix):

                def fail_one(cwd, args, _prefix=prefix):
                    if tuple(args[: len(_prefix)]) == _prefix:
                        return subprocess.CompletedProcess(args, 128, "", "boom")
                    return real_run_git(cwd, args)

                with mock.patch.object(review_guard_git, "_run_git", fail_one):
                    delta, fallback_reason = self._compute()

                self.assertEqual(reason, fallback_reason)
                assert delta is not None
                self.assertEqual(review_session_body.REVIEW_SCOPE_FULL, delta["mode"])
                self.assertNotIn("src/", self._scope_section(delta))
