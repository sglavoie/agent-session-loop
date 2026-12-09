"""The restricted audit launch argv, failures and checkout guards."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    harness_failures,
    harnesses,
    supervisor_audit,
    supervisor_audit_vocabulary,
)
from tests.support import init_git_repo
from tests.support_supervisor_audit_restricted import (
    BYPASS_FLAGS,
    RestrictedAuditFixture,
    _RecordingHarness,
)


class RestrictedAuditGuardTests(RestrictedAuditFixture):
    def test_audit_argv_never_carries_bypass_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()

            for harness in harnesses.HARNESS_NAMES:
                invocation = supervisor_audit.build_audit_invocation(
                    self._role(harness),
                    run_dir=run_dir,
                    prompt="Audit this run.",
                    last_message_path=run_dir / "last.txt",
                )

                for flag in BYPASS_FLAGS:
                    self.assertNotIn(flag, invocation.argv, harness)

    def test_the_audit_runs_from_a_directory_outside_the_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, _, _, run_dir = self._workspace(Path(tmp))

            workdir = supervisor_audit.audit_workdir(run_dir)
            roots = supervisor_audit.audit_read_roots(run_dir)

            self.assertTrue(workdir.is_dir())
            self.assertEqual(run_dir / supervisor_audit.AUDIT_WORKDIR_NAME, workdir)
            self.assertNotIn(workspace.resolve(), [root.resolve() for root in roots])
            for root in roots:
                self.assertFalse(root.resolve().is_relative_to(workspace.resolve()))

    def test_an_audit_that_mutates_the_workspace_is_unavailable(self) -> None:
        for harness in harnesses.HARNESS_NAMES:
            with self.subTest(harness=harness), tempfile.TemporaryDirectory() as tmp:
                workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
                fake = _RecordingHarness(writes=workspace / "app" / "escaped.txt")

                result = self._run(
                    harness, Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
                )

                self.assertEqual("workspace-changed", result.outcome)
                self.assertEqual("unavailable", result.state)
                self.assertEqual(
                    supervisor_audit.REASON_WORKSPACE_CHANGED, result.reason
                )
                self.assertIn("app", (result.workspace_change or {})["changed"])

    def test_a_failed_launch_carries_its_classification_and_redacted_streams(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            fake = _RecordingHarness(
                returncode=1,
                stdout="chatter\n" * 4000,
                stderr=(
                    "cloning https://user:hunter2@example.com/app\n"
                    '{"error": {"message": "Selected model is at capacity.", '
                    '"codex_error_info": "server_overloaded"}}'
                ),
            )

            result = self._run(
                "claude", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
            )

            self.assertEqual("transport-error", result.outcome)
            assert result.classification is not None
            self.assertEqual(
                harness_failures.MODEL_CAPACITY_MARKER, result.classification.marker
            )
            self.assertTrue(result.classification.retryable)
            self.assertIn("at capacity", result.classification.evidence)
            # The provider's own words survive, the credential does not.
            self.assertIn("server_overloaded", result.stderr_tail)
            self.assertNotIn("hunter2", result.stderr_tail)
            self.assertLessEqual(
                len(result.stdout_tail.encode("utf-8")),
                supervisor_audit.MAX_HARNESS_TAIL_BYTES,
            )
            # The tail is the end of the stream, where the error is.
            self.assertTrue(result.stderr_tail.endswith('"server_overloaded"}}'))

    def test_a_write_to_an_unregistered_sibling_leaves_the_audit_available(
        self,
    ) -> None:
        """A concurrent run's worktree is outside the boundary this checks."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            init_git_repo(workspace / "sibling")
            fake = _RecordingHarness(writes=workspace / "sibling" / "escaped.txt")

            result = self._run(
                "claude", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
            )

            self.assertEqual("ok", result.outcome)
            self.assertEqual("pending", result.state)
            self.assertIsNone(result.workspace_change)
            self.assertFalse(
                (
                    run_dir / supervisor_audit_vocabulary.WORKSPACE_CHANGE_ARTIFACT_NAME
                ).exists()
            )

    def test_a_symlinked_registered_checkout_is_not_audited_as_its_target(
        self,
    ) -> None:
        """An identical clone reached through a link is a topology change."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            checkout = workspace / "app"
            twin = Path(tmp) / "twin"
            subprocess.run(
                ["git", "clone", str(checkout), str(twin)],
                text=True,
                capture_output=True,
                check=True,
            )

            def swap() -> None:
                shutil.rmtree(checkout)
                checkout.symlink_to(twin)

            fake = _RecordingHarness(action=swap)

            result = self._run(
                "claude", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
            )

            self.assertEqual("workspace-changed", result.outcome)
            self.assertEqual("unavailable", result.state)
            self.assertEqual(supervisor_audit.REASON_WORKSPACE_CHANGED, result.reason)
            self.assertEqual(["app"], (result.workspace_change or {})["removed"])
            self.assertEqual({}, (result.workspace_change or {})["changed"])

    def test_a_checkout_symlinked_before_the_audit_cannot_be_audited(self) -> None:
        """Both snapshots omit it, so the empty comparison must not read as ok."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            checkout = workspace / "app"
            twin = Path(tmp) / "twin"
            subprocess.run(
                ["git", "clone", str(checkout), str(twin)],
                text=True,
                capture_output=True,
                check=True,
            )
            shutil.rmtree(checkout)
            checkout.symlink_to(twin)
            fake = _RecordingHarness()

            result = self._run(
                "claude", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
            )

            self.assertEqual("unavailable", result.outcome)
            self.assertEqual("unavailable", result.state)
            self.assertEqual(
                supervisor_audit.REASON_WORKSPACE_EVIDENCE_UNAVAILABLE, result.reason
            )
            self.assertIsNone(result.workspace_change)
            self.assertEqual([], fake.calls)

    def test_a_registered_repository_that_stops_being_a_worktree_is_unavailable(
        self,
    ) -> None:
        """Fail-closed probe evidence after the turn is silence, not an all-clear."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            checkout = workspace / "app"
            fake = _RecordingHarness(action=lambda: shutil.rmtree(checkout / ".git"))

            result = self._run(
                "claude", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
            )

            self.assertEqual("unavailable", result.outcome)
            self.assertEqual("unavailable", result.state)
            self.assertEqual(
                supervisor_audit.REASON_WORKSPACE_EVIDENCE_UNAVAILABLE, result.reason
            )
            self.assertIsNone(result.workspace_change)
            self.assertEqual(1, len(fake.calls))

    def test_a_registered_repository_unfingerprintable_throughout_is_refused(
        self,
    ) -> None:
        """Unavailable on both sides compares as unchanged, so it cannot be graded."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            checkout = workspace / "app"
            shutil.rmtree(checkout / ".git")
            escaped = checkout / "escaped.txt"
            fake = _RecordingHarness(writes=escaped)

            result = self._run(
                "claude", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
            )

            self.assertEqual("unavailable", result.outcome)
            self.assertEqual("unavailable", result.state)
            self.assertEqual(
                supervisor_audit.REASON_WORKSPACE_EVIDENCE_UNAVAILABLE, result.reason
            )
            self.assertIsNone(result.workspace_change)
            self.assertEqual([], fake.calls)
            self.assertFalse(escaped.exists())

    def test_a_synthesized_run_root_that_is_not_a_worktree_is_still_audited(
        self,
    ) -> None:
        """A plan that registered nothing keeps the audit its run root allows."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            fake = _RecordingHarness()

            result = self._run(
                "claude",
                Path(tmp),
                fake,
                workspace,
                plan_dir,
                state_dir,
                run_dir,
                repositories=(".",),
                registry_declared=False,
            )

            self.assertEqual("ok", result.outcome)
            self.assertEqual("pending", result.state)
            self.assertEqual(1, len(fake.calls))

    def test_the_same_root_declared_by_a_registry_is_refused(self) -> None:
        """The legacy tolerance follows the caller's claim, not the path."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            fake = _RecordingHarness()

            result = self._run(
                "claude",
                Path(tmp),
                fake,
                workspace,
                plan_dir,
                state_dir,
                run_dir,
                repositories=(".",),
            )

            self.assertEqual("unavailable", result.outcome)
            self.assertEqual(
                supervisor_audit.REASON_WORKSPACE_EVIDENCE_UNAVAILABLE, result.reason
            )
            self.assertEqual([], fake.calls)


if __name__ == "__main__":
    unittest.main()
