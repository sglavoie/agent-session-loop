# ruff: noqa: F403, F405
"""Checkpoint recovery when two registered aliases share one Git store."""

from __future__ import annotations

from tests.asl_scope_recovery_test_support import *


class SharedStoreCheckpointTests(unittest.TestCase):
    def test_checkpoint_ref_move_seen_by_sibling_alias_is_accepted(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        workspace = root / "workspace"
        origin = "git@github.com:example/notes.git"
        notes = init_multi_repo_workspace(workspace, (("notes", "notes", origin),))[
            "notes"
        ]
        # The second alias is a linked worktree of the first: one ref namespace.
        pi = workspace / "pi"
        git_stdout(notes, "worktree", "add", "-b", "pi", str(pi))
        specs = (("notes", "notes", origin), ("pi", "pi", origin))
        plan = root / "plan"
        write_multi_repo_plan(plan, ("pending",), specs=specs)
        session = plan / "session-1.md"
        session.write_text(
            session.read_text()
            .replace(
                "**Reads repositories**: notes, pi", "**Reads repositories**: notes"
            )
            .replace(
                "**Writes repositories**: notes, pi", "**Writes repositories**: notes"
            )
        )
        registry = plans_registry.read_repository_registry(plan)
        resolved = workspaces.resolve_workspace(workspace, registry)
        plans_metadata.save_workspace_plan_metadata(plan, workspace, registry.digest)
        state_dir = root / "state"
        event_path = state.plan_state_dir(plan, state_dir) / events.EVENTS_FILE_NAME
        events.append_event(
            event_path,
            events.Event(
                name=events.RUN_STARTED_EVENT,
                payload={
                    "run_id": "rejected",
                    "workspace_root": str(resolved.root),
                    "registry_digest": registry.digest,
                    "commit_mode": "per-session",
                    "repositories": [
                        dict(
                            alias=r.alias,
                            path=r.repository.path,
                            origin=r.repository.origin,
                            resolved_root=str(r.root),
                        )
                        for r in resolved.repositories
                    ],
                },
            ),
        )

        def capture():
            return repository_evidence.capture_registered_snapshot(
                workspace, plan, ("notes", "pi")
            )

        before = capture()
        (notes / "README.md").write_text("retained work\n")
        git_stdout(pi, "commit", "--allow-empty", "-m", "independent")
        after = capture()
        guard = workspace_evidence._workspace_write_guard_evidence(
            workspace=resolved,
            scope=plans_session_scope.SessionScope(reads=("notes",), writes=("notes",)),
            comparison=repository_evidence.compare_workspace_snapshots(before, after),
            exclude=(),
            include_ignored=False,
        )
        guard.update(session_id="1", snapshot_before=before, snapshot_after=after)
        events.append_event(
            event_path,
            events.Event(
                name=events.RUN_PAUSED_EVENT,
                payload={
                    "run_id": "rejected",
                    "reason": events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
                    "details": {"session_id": "1", "workspace_write_guard": guard},
                },
            ),
        )

        def invoke(*args):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = cli.main(
                    [
                        "acknowledge-external-changes",
                        str(plan),
                        "--session",
                        "1",
                        "--repository",
                        "pi",
                        "--state-dir",
                        str(state_dir),
                        "--json",
                        *args,
                    ]
                )
            return code, json.loads(output.getvalue())

        code, preview = invoke()
        self.assertEqual(0, code, preview)
        code, result = invoke(
            "--accept",
            preview["evidence_digest"],
            "--reason",
            "Independent work authorized",
            "--checkpoint-retained",
        )
        self.assertEqual(0, code, result)
        self.assertEqual(
            git_stdout(notes, "rev-parse", "HEAD"), result["checkpoints"]["notes"]
        )
