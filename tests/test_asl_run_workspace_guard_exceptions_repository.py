"""Workspace guard repository mutation exception tests."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from unittest import mock

from agent_session_loop import (
    events,
    harnesses,
    plans_metadata,
    plans_registry,
    turn_execution_artifacts,
    verification_models,
)
from tests.asl_run_workspace_guard_support import WorkspaceGuardCase
from tests.support import (
    DEFAULT_MULTI_REPO_SPECS,
    _contract_block,
    init_git_repo,
    write_multi_repo_plan,
)

ASL_TEST_LANE = "integration"


class WorkspaceGuardRepositoryTests(WorkspaceGuardCase):
    def test_unregistered_sibling_write_does_not_pause_the_run(self) -> None:
        sibling = self.workspace_root / "unrelated-active-work"
        init_git_repo(sibling)

        def mutate_sibling(*args: object, **kwargs: object) -> harnesses.HarnessResult:
            (sibling / "concurrent.txt").write_text(
                "another run is working here\n", encoding="utf-8"
            )
            return self._completed_harness_result(*args, **kwargs)

        with mock.patch.object(
            harnesses,
            "run_harness",
            side_effect=mutate_sibling,
        ):
            exit_code, payload = self._invoke("collateral-write-run")

        self.assertEqual(0, exit_code)
        self.assertEqual([], self._pause_reasons())
        self.assertTrue(payload["turns"][0]["workspace_write_guard"]["passed"])
        self.assertIn(
            "- **Status**: complete",
            (self.plan_dir / "session-1.md").read_text(encoding="utf-8"),
        )
        self.assertTrue((sibling / "concurrent.txt").is_file())

    def test_registered_repository_removal_still_pauses(self) -> None:
        removed = self.repositories["OAK"]

        def remove_then_complete(
            *args: object, **kwargs: object
        ) -> harnesses.HarnessResult:
            shutil.rmtree(removed)
            return self._completed_harness_result(*args, **kwargs)

        with mock.patch.object(
            harnesses,
            "run_harness",
            side_effect=remove_then_complete,
        ):
            exit_code, payload = self._invoke("removed-repository-run")

        self.assertEqual(1, exit_code)
        self.assertEqual(
            events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
            payload["pause_reason"],
        )
        guard = payload["turns"][0]["workspace_write_guard"]
        self.assertEqual(["tundra_OAK"], guard["removed"])
        self.assertEqual("repository-removed", guard["violations"][0]["kind"])
        self.assertIn(
            "- **Status**: pending",
            (self.plan_dir / "session-1.md").read_text(encoding="utf-8"),
        )

    def test_registered_repository_symlink_swap_still_pauses(self) -> None:
        registered = self.repositories["OAK"]
        twin = self.tmp_path / "oak-twin"
        subprocess.run(
            ["git", "clone", str(registered), str(twin)],
            text=True,
            capture_output=True,
            check=True,
        )

        def swap_then_complete(
            *args: object, **kwargs: object
        ) -> harnesses.HarnessResult:
            shutil.rmtree(registered)
            registered.symlink_to(twin)
            return self._completed_harness_result(*args, **kwargs)

        with mock.patch.object(
            harnesses,
            "run_harness",
            side_effect=swap_then_complete,
        ):
            exit_code, payload = self._invoke("symlinked-repository-run")

        self.assertEqual(1, exit_code)
        self.assertEqual(
            events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
            payload["pause_reason"],
        )
        guard = payload["turns"][0]["workspace_write_guard"]
        self.assertEqual(["tundra_OAK"], guard["removed"])
        self.assertEqual("repository-removed", guard["violations"][0]["kind"])
        self.assertTrue(registered.is_symlink())
        self.assertIn(
            "- **Status**: pending",
            (self.plan_dir / "session-1.md").read_text(encoding="utf-8"),
        )

    def test_post_harness_system_exit_records_scope_violation(self) -> None:
        target = self.repositories["OAK"] / "README.md"

        def mutate_then_exit(*_args: object, **_kwargs: object) -> None:
            target.write_text("retained system-exit mutation\n", encoding="utf-8")
            raise SystemExit(9)

        with (
            mock.patch.object(
                harnesses,
                "run_harness",
                side_effect=self._completed_harness_result,
            ),
            mock.patch.object(
                turn_execution_artifacts,
                "write_turn_artifacts",
                side_effect=mutate_then_exit,
            ),
            self.assertRaises(SystemExit) as raised,
        ):
            self._invoke("system-exit-run")

        self.assertEqual(9, raised.exception.code)
        self.assertIn(
            events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
            self._pause_reasons(),
        )
        self.assertIn(
            "- **Status**: pending",
            (self.plan_dir / "session-1.md").read_text(encoding="utf-8"),
        )

    def test_post_harness_keyboard_interrupt_records_scope_violation(self) -> None:
        target = self.repositories["OAK"] / "README.md"

        def mutate_then_interrupt(*_args: object, **_kwargs: object) -> None:
            target.write_text("retained interrupted mutation\n", encoding="utf-8")
            raise KeyboardInterrupt

        with (
            mock.patch.object(
                harnesses,
                "run_harness",
                side_effect=self._completed_harness_result,
            ),
            mock.patch.object(
                turn_execution_artifacts,
                "write_turn_artifacts",
                side_effect=mutate_then_interrupt,
            ),
        ):
            exit_code, payload = self._invoke("keyboard-interrupt-run")

        self.assertEqual(1, exit_code)
        self.assertEqual(
            events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
            payload["pause_reason"],
        )
        self.assertNotEqual("interrupted", payload["pause_reason"])
        self.assertIn(
            "- **Status**: pending",
            (self.plan_dir / "session-1.md").read_text(encoding="utf-8"),
        )

    def test_scope_repair_requirement_gates_named_later_session(self) -> None:
        specs = DEFAULT_MULTI_REPO_SPECS[:2]
        contracts_by_id = {
            session_id: _contract_block(
                '{"type": "file_exists", "repo": "SVC", '
                '"path": "README.md", "name": "svc-readme"}',
                session=session_id,
            )
            for session_id in ("1", "2")
        }
        write_multi_repo_plan(
            self.plan_dir,
            ("pending", "pending"),
            specs=specs,
            contracts_by_id=contracts_by_id,
        )
        for session_id in ("1", "2"):
            session_path = self.plan_dir / f"session-{session_id}.md"
            session_path.write_text(
                session_path.read_text(encoding="utf-8").replace(
                    "**Reads repositories**: SVC, OAK\n"
                    "**Writes repositories**: SVC, OAK",
                    "**Reads repositories**: SVC\n**Writes repositories**: SVC",
                ),
                encoding="utf-8",
            )
        registry = plans_registry.read_repository_registry(self.plan_dir)
        assert registry is not None
        plans_metadata.save_workspace_plan_metadata(
            self.plan_dir,
            self.workspace_root,
            registry.digest,
        )
        self.context = verification_models.VerificationContext.from_plan(
            self.plan_dir,
            self.workspace_root,
        )

        reached: list[str] = []

        def complete_session(name: str, **kwargs: object) -> harnesses.HarnessResult:
            prompt = str(kwargs.get("prompt", ""))
            session_id = "2" if "session-2.md" in prompt else "1"
            reached.append(session_id)
            if session_id == "2":
                (self.repositories["OAK"] / "README.md").write_text(
                    "retained out-of-scope mutation\n",
                    encoding="utf-8",
                )
            session_path = self.plan_dir / f"session-{session_id}.md"
            session_path.write_text(
                session_path.read_text(encoding="utf-8").replace(
                    "- **Status**: pending", "- **Status**: complete", 1
                ),
                encoding="utf-8",
            )
            return harnesses.HarnessResult(
                name=name,
                argv=["fake"],
                returncode=0,
                stdout="ok\n",
                stderr="",
            )

        with mock.patch.object(
            harnesses,
            "run_harness",
            side_effect=complete_session,
        ):
            first_exit, first_payload = self._invoke("scope-run-1")

        self.assertEqual(1, first_exit)
        self.assertEqual(["1", "2"], reached)
        self.assertEqual(
            events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
            first_payload["pause_reason"],
        )

        first_session = self.plan_dir / "session-1.md"
        first_session.write_text(
            first_session.read_text(encoding="utf-8").replace(
                "- **Status**: complete", "- **Status**: pending", 1
            ),
            encoding="utf-8",
        )
        reached.clear()

        with mock.patch.object(
            harnesses,
            "run_harness",
            side_effect=complete_session,
        ):
            second_exit, second_payload = self._invoke("scope-run-2")

        self.assertEqual(1, second_exit)
        self.assertEqual(["1"], reached)
        self.assertEqual(
            events.PAUSE_REASON_WORKSPACE_WRITE_SCOPE_VIOLATION,
            second_payload["pause_reason"],
        )


if __name__ == "__main__":
    unittest.main()
