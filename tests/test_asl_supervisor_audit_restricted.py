"""The restricted audit's workspace-activity records and profile enforcement."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    assurance_ledger,
    assurance_models_artifacts,
    harness_claude,
    supervisor_audit,
    supervisor_audit_vocabulary,
)
from agent_session_loop.assurance_models_summary import AuditRole
from tests.support import git_stdout
from tests.support_supervisor_audit import RUN_ID
from tests.support_supervisor_audit_restricted import (
    RestrictedAuditFixture,
    _RecordingHarness,
)


class RestrictedAuditTests(RestrictedAuditFixture):
    def test_workspace_activity_is_recorded_without_claiming_a_writer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            fake = _RecordingHarness(writes=workspace / "app" / "escaped.txt")

            result = self._run(
                "claude", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
            )

            artifact = (
                run_dir / supervisor_audit_vocabulary.WORKSPACE_CHANGE_ARTIFACT_NAME
            )
            recorded = json.loads(artifact.read_text(encoding="utf-8"))
            self.assertEqual("unattributed", recorded["attribution"]["status"])
            self.assertEqual(
                "snapshot-comparison-has-no-writer-identity",
                recorded["attribution"]["reason"],
            )
            self.assertEqual(result.workspace_change, recorded["comparison"])
            self.assertEqual(
                {"root": str(workspace)}, recorded["comparison"]["workspace"]
            )
            self.assertFalse((state_dir / assurance_ledger.LEDGER_FILE_NAME).exists())
            self.assertFalse(
                (run_dir / supervisor_audit_vocabulary.MUTATION_ARTIFACT_NAME).exists()
            )

    def test_operator_process_activity_invalidates_without_attribution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            path = workspace / "app" / "operator.txt"
            fake = _RecordingHarness(
                action=lambda: subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "from pathlib import Path; import sys; "
                        "Path(sys.argv[1]).write_text('operator edit')",
                        str(path),
                    ],
                    capture_output=True,
                    check=True,
                )
            )
            result = self._run(
                "codex", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
            )
            self.assertEqual("unavailable", result.state)
            self.assertEqual("workspace-changed", result.outcome)
            self.assertFalse((state_dir / assurance_ledger.LEDGER_FILE_NAME).exists())

    def test_losing_the_change_artifact_does_not_accept_the_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            fake = _RecordingHarness(writes=workspace / "app" / "escaped.txt")
            with mock.patch.object(
                assurance_models_artifacts,
                "write_audit_json",
                side_effect=OSError("disk-full"),
            ):
                result = self._run(
                    "codex", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
                )

            self.assertEqual("unavailable", result.state)
            self.assertEqual("workspace-changed", result.outcome)
            self.assertIsNotNone(result.workspace_change)

    def test_ref_changes_preserve_the_remote_tracking_exception(self) -> None:
        for ref, expected in (
            ("refs/remotes/origin/main", "ok"),
            ("refs/heads/sneaky", "workspace-changed"),
            ("refs/tags/sneaky", "workspace-changed"),
        ):
            with self.subTest(ref=ref), tempfile.TemporaryDirectory() as tmp:
                workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
                app = workspace / "app"
                head = git_stdout(app, "rev-parse", "HEAD").strip()
                fake = _RecordingHarness(
                    action=lambda ref=ref, head=head, app=app: subprocess.run(
                        ["git", "update-ref", ref, head],
                        cwd=app,
                        capture_output=True,
                        check=True,
                    )
                )
                result = self._run(
                    "claude", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
                )
                self.assertEqual(expected, result.outcome)
                if expected == "workspace-changed":
                    refs = (result.workspace_change or {})["changed"]["app"][
                        "refs_added"
                    ]
                    self.assertEqual([ref], [entry["ref"] for entry in refs])

    def test_an_audit_that_leaves_the_workspace_alone_completes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            fake = _RecordingHarness()

            result = self._run(
                "copilot", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir
            )

            self.assertEqual("ok", result.outcome)
            self.assertEqual("pending", result.state)
            self.assertIsNone(result.workspace_change)
            self.assertFalse(
                (
                    run_dir / supervisor_audit_vocabulary.WORKSPACE_CHANGE_ARTIFACT_NAME
                ).exists()
            )

    def test_the_auditor_is_launched_read_only_without_the_plan_directory(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            fake = _RecordingHarness()

            self._run("codex", Path(tmp), fake, workspace, plan_dir, state_dir, run_dir)

            call = fake.calls[0]
            self.assertIsNone(call["plan_dir"])
            self.assertFalse(call["unsafe_bypass"])
            self.assertEqual("audit-read-only", call["access"].name)
            self.assertEqual(run_dir / supervisor_audit.AUDIT_WORKDIR_NAME, call["cwd"])

    def test_a_harness_that_cannot_enforce_the_profile_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace, plan_dir, state_dir, run_dir = self._workspace(Path(tmp))
            fake = _RecordingHarness()
            role = AuditRole(
                harness="claude",
                implementation_harness="codex",
                source="explicit",
                timeout_seconds=30.0,
            )
            unenforceable = harness_claude.ClaudeAdapter
            self.addCleanup(setattr, unenforceable, "enforces_audit_read_only", True)
            unenforceable.enforces_audit_read_only = False

            result = supervisor_audit.run_restricted_audit(
                role,
                run_dir=run_dir,
                run_id=RUN_ID,
                workspace_root=workspace,
                plan_dir=plan_dir,
                prompt="Audit this run.",
                repositories=("app",),
                state_dir=state_dir,
                _run_harness_fn=fake,
            )

            self.assertEqual("unavailable", result.outcome)
            self.assertEqual("profile-unenforceable", result.reason)
            self.assertEqual([], fake.calls)


if __name__ == "__main__":
    unittest.main()
