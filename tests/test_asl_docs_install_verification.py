"""Install verification and startup-context install tests.

Split from tests/test_asl_docs_workflow_and_install.py."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    install_verify,
    install_verify_common,
    install_verify_smoke,
    startup_context,
)
from tests.support import (
    REPO_ROOT,
)


class InstallVerificationTests(unittest.TestCase):
    def _install_fake_home_links(self, home: Path) -> Path:
        fake_bin = home / ".local/bin"
        fake_bin.mkdir(parents=True)
        (fake_bin / "asl").symlink_to(REPO_ROOT / "bin/.local/bin/asl")

        skill_dirs = [
            path
            for path in (REPO_ROOT / "skills").iterdir()
            if path.is_dir()
            and (
                (path / "SKILL.md").exists()
                or path.name in install_verify_common.SUPPORT_DIRS
            )
        ]
        for root, _harness in install_verify_common.DEFAULT_HARNESS_ROOTS:
            install_root = home / root / "skills"
            install_root.mkdir(parents=True)
            for skill_dir in skill_dirs:
                (install_root / skill_dir.name).symlink_to(
                    skill_dir,
                    target_is_directory=True,
                )

        roots = install_verify_common.discover_harness_roots(home, {}).found
        for target in startup_context.context_targets(roots):
            context_file = home / target.installed_path
            context_file.write_text(
                startup_context.render_block(target.harness) + "\n",
                encoding="utf-8",
            )
        return fake_bin

    def test_verify_install_accepts_links_to_this_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            fake_bin = self._install_fake_home_links(home)

            payload = install_verify.verify_install(
                repo_root=REPO_ROOT,
                home=home,
                path_env=str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
                env={},
            )

            self.assertTrue(payload["ok"], payload["failures"])
            checks = payload["checks"]
            self.assertIn("asl-path", {check["name"] for check in checks})
            self.assertIn("status-smoke", {check["name"] for check in checks})
            status_smoke = next(
                check for check in checks if check["name"] == "status-smoke"
            )
            self.assertIn("omitted parallel_validation_path", status_smoke["detail"])

    def test_verify_install_reports_a_missing_references_link(self) -> None:
        # Every skill's relative ``../references/<file>`` read goes through it.
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            fake_bin = self._install_fake_home_links(home)
            (home / ".claude/skills/references").unlink()

            payload = install_verify.verify_install(
                repo_root=REPO_ROOT,
                home=home,
                path_env=str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
                env={},
            )

            self.assertFalse(payload["ok"])
            self.assertTrue(
                any(
                    failure["name"] == "skill-link"
                    and ".claude/skills/references is missing" in failure["detail"]
                    for failure in payload["failures"]
                ),
                payload["failures"],
            )

    def test_verify_install_accepts_stow_folded_skill_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            fake_bin = self._install_fake_home_links(home)
            folded = home / ".claude/skills/plan-iterate"
            folded.unlink()
            folded.mkdir()
            (folded / "SKILL.md").symlink_to(REPO_ROOT / "skills/plan-iterate/SKILL.md")

            payload = install_verify.verify_install(
                repo_root=REPO_ROOT,
                home=home,
                path_env=str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
                env={},
            )

            self.assertTrue(payload["ok"], payload["failures"])

    def test_verify_install_rejects_stale_session_run_skill_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            fake_bin = self._install_fake_home_links(home)
            stale_skill = home / ".codex/skills/session-run"
            stale_skill.unlink()
            stale_skill.mkdir()
            (stale_skill / "SKILL.md").write_text(
                "\n".join(
                    [
                        "# stale session-run",
                        "",
                        "**Explicit flag**: `<plan-dir>/ --session <ID>` runs exactly",
                        "",
                    ]
                ),
                encoding="utf-8",
            )

            payload = install_verify.verify_install(
                repo_root=REPO_ROOT,
                home=home,
                path_env=str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
                env={},
            )

            self.assertFalse(payload["ok"])
            self.assertTrue(
                any(
                    failure["name"] == "session-run-content"
                    for failure in payload["failures"]
                )
            )

    def test_status_smoke_marks_its_child_as_an_install_verify_invocation(
        self,
    ) -> None:
        captured: list[dict[str, str]] = []

        def _fake_run(argv, **kwargs):
            captured.append(dict(kwargs["env"]))
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="stub")

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            with mock.patch.object(install_verify_smoke.subprocess, "run", _fake_run):
                install_verify_smoke._check_status_smoke(
                    active_asl="/usr/bin/true",
                    home=home,
                    path_env="/usr/bin",
                )

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["ASL_INVOCATION_ORIGIN"], "install-verify")
        self.assertEqual(captured[0]["PATH"], "/usr/bin")
