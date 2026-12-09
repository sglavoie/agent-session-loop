"""The checkout installer: wrappers and skills linked into a home, atomically."""

from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
from unittest import mock

from .support_asl_install_links import (
    DEFAULT_SKILL_DIRS,
    InstallLinksCase,
    install_links,
)

ASL_TEST_PORTABLE = True


class InstallLinksTests(InstallLinksCase):
    def test_links_wrappers_and_every_skill_into_each_harness(self) -> None:
        self.install()

        for name in install_links.WRAPPERS:
            link = self.home / ".local/bin" / name
            self.assertEqual(
                os.readlink(link), os.fspath(self.repo / "bin/.local/bin" / name)
            )
        for install_dir in DEFAULT_SKILL_DIRS:
            for name in ("asl", "session-run", "references"):
                link = self.home / install_dir / name
                self.assertEqual(
                    os.readlink(link), os.fspath(self.repo / "skills" / name)
                )

    def test_a_second_install_changes_nothing(self) -> None:
        self.install()

        self.assertEqual(self.install(), [])

    def test_takes_over_a_link_owned_by_another_checkout(self) -> None:
        other = self.root / "other/skills/asl"
        other.mkdir(parents=True)
        link = self.home / ".claude/skills/asl"
        link.parent.mkdir()
        link.symlink_to(other)

        changes = self.install()

        self.assertEqual(os.readlink(link), os.fspath(self.repo / "skills/asl"))
        self.assertIn(f"relinked: {link} -> {self.repo / 'skills/asl'}", changes)
        self.assertTrue(other.is_dir())

    def test_refuses_to_shadow_real_content(self) -> None:
        real = self.home / ".codex/skills/asl"
        real.mkdir(parents=True)

        with self.assertRaises(install_links.InstallError):
            self.install()

        self.assertTrue(real.is_dir())
        self.assertFalse(real.is_symlink())

    def test_a_conflict_in_a_later_root_changes_nothing_anywhere(self) -> None:
        real = self.home / ".copilot/skills/session-run"
        real.mkdir(parents=True)
        (self.home / ".claude/skills").mkdir()
        stale = self.home / ".claude/skills/gone"
        stale.symlink_to(self.repo / "skills/gone")

        with self.assertRaises(install_links.InstallError) as raised:
            self.install()

        message = str(raised.exception)
        self.assertIn("nothing was changed", message)
        self.assertIn(f"{real} exists and is not a symlink", message)
        self.assertIn("move it aside or delete it, then re-run", message)
        self.assertEqual(raised.exception.changes, [])
        self.assertFalse((self.home / ".local").exists())
        self.assertFalse((self.home / ".claude/skills/asl").exists())
        self.assertFalse((self.home / ".codex/skills").exists())
        self.assertTrue(stale.is_symlink(), "a failed preflight prunes nothing")

    def test_every_conflict_is_named_at_once(self) -> None:
        for install_dir in (".claude/skills/asl", ".codex/skills/references"):
            (self.home / install_dir).mkdir(parents=True)

        with self.assertRaises(install_links.InstallError) as raised:
            self.install()

        self.assertIn(str(self.home / ".claude/skills/asl"), str(raised.exception))
        self.assertIn(
            str(self.home / ".codex/skills/references"), str(raised.exception)
        )

    def test_a_dangling_symlink_parent_is_a_conflict_not_a_crash(self) -> None:
        local = self.home / ".local"
        local.mkdir()
        (local / "bin").symlink_to(self.root / "gone")

        with self.assertRaises(install_links.InstallError) as raised:
            self.install()

        self.assertIn(f"{local / 'bin'} is not a directory", str(raised.exception))
        self.assertEqual(1, str(raised.exception).count(str(local / "bin")))
        self.assertFalse((self.home / ".claude/skills").exists())

    def test_a_regular_file_parent_is_a_conflict_not_a_crash(self) -> None:
        (self.home / ".local").write_text("not a directory\n")

        with self.assertRaises(install_links.InstallError) as raised:
            self.install()

        self.assertIn(
            f"{self.home / '.local'} is not a directory", str(raised.exception)
        )

    def test_link_reports_an_unmakeable_parent_as_an_install_error(self) -> None:
        blocker = self.root / "blocker"
        blocker.write_text("x\n")

        with (
            mock.patch.object(install_links, "conflict", return_value=None),
            self.assertRaises(install_links.InstallError) as raised,
        ):
            install_links.link(
                self.repo / "skills/asl", blocker / "sub/asl", dry_run=False
            )

        self.assertIn(f"cannot create {blocker / 'sub'}", str(raised.exception))

    def test_main_prints_the_changes_made_before_a_late_error(self) -> None:
        def failing_prune(*_args: object, **_kwargs: object) -> list[str]:
            raise OSError("disk on fire")

        environ = {
            name: value
            for name, value in os.environ.items()
            if name not in ("CLAUDE_CONFIG_DIR", "ASL_CLAUDE_CONFIG_DIRS")
        }
        environ["PATH"] = str(self.home / ".local/bin")
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(install_links, "REPO_ROOT", self.repo),
            mock.patch.object(install_links, "prune", failing_prune),
            mock.patch.dict(os.environ, environ, clear=True),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = install_links.main(["--home", str(self.home)])

        self.assertEqual(code, 1)
        self.assertIn(f"linked: {self.home / '.local/bin/asl'}", stdout.getvalue())
        self.assertIn("2 change(s) above were made", stderr.getvalue())
        self.assertIn("disk on fire", stderr.getvalue())

    def test_a_leftover_staging_directory_does_not_stop_a_relink(self) -> None:
        # A killed install of an older version left its fixed-name staging
        # entry behind as a directory; the preflight never looks there.
        self.install()
        skills = self.home / ".claude/skills"
        (skills / ".asl.asl-install").mkdir()
        (skills / "asl").unlink()
        (skills / "asl").symlink_to(self.root / "elsewhere")

        self.install()

        self.assertEqual(
            os.fspath(self.repo / "skills/asl"), os.readlink(skills / "asl")
        )
        self.assertEqual(
            [".asl.asl-install"],
            sorted(
                entry.name for entry in skills.iterdir() if entry.name.startswith(".")
            ),
        )

    def test_a_failed_swap_leaves_no_staging_link_behind(self) -> None:
        destination = self.home / ".claude/skills/asl"
        with (
            mock.patch.object(
                install_links.os, "replace", side_effect=OSError(5, "EIO")
            ),
            self.assertRaises(OSError),
        ):
            install_links.link(self.repo / "skills/asl", destination, dry_run=False)
        self.assertEqual([], list(destination.parent.iterdir()))

    def test_prunes_links_whose_skill_is_gone(self) -> None:
        self.install()
        (self.repo / "skills/session-run/SKILL.md").unlink()
        (self.repo / "skills/session-run").rmdir()

        self.install()

        for install_dir in DEFAULT_SKILL_DIRS:
            self.assertFalse((self.home / install_dir / "session-run").is_symlink())

    def test_leaves_unrelated_links_alone(self) -> None:
        unrelated = self.home / ".claude/skills/bn"
        unrelated.parent.mkdir()
        unrelated.symlink_to(self.root / "dotfiles/skills/bn")

        self.install()

        self.assertTrue(unrelated.is_symlink())

    def test_rejects_a_skill_directory_without_skill_md(self) -> None:
        (self.repo / "skills/stray").mkdir()
        (self.repo / "skills/stray/notes.md").write_text("x\n")

        with self.assertRaises(install_links.InstallError) as raised:
            self.install()

        self.assertFalse((self.home / ".claude/skills").exists())
        message = str(raised.exception)
        self.assertIn("SUPPORT_DIRS", message)
        self.assertIn("delete it if it is left over from a removed skill", message)

    def make_leftover(self, name: str) -> Path:
        """What removing a skill from git leaves: ignored cache residue only."""
        leftover = self.repo / "skills" / name
        (leftover / "scripts/__pycache__").mkdir(parents=True)
        (leftover / "scripts/__pycache__/helper.cpython-314.pyc").write_bytes(b"x")
        (leftover / ".DS_Store").write_bytes(b"x")
        return leftover

    def test_a_cache_only_leftover_directory_is_skipped_not_fatal(self) -> None:
        self.make_leftover("removed")
        (self.repo / "skills/empty").mkdir()

        self.install()

        self.assertTrue((self.home / ".claude/skills/asl").is_symlink())
        for install_dir in DEFAULT_SKILL_DIRS:
            for name in ("removed", "empty"):
                self.assertFalse((self.home / install_dir / name).is_symlink())

    def test_a_leftover_with_real_content_is_still_rejected(self) -> None:
        leftover = self.make_leftover("half")
        (leftover / "scripts/helper.py").write_text("x\n")

        with self.assertRaises(install_links.InstallError):
            self.install()

    def test_prunes_links_to_a_skill_reduced_to_cache_residue(self) -> None:
        self.install()
        skill = self.repo / "skills/session-run"
        (skill / "SKILL.md").unlink()
        (skill / "__pycache__").mkdir()
        (skill / "__pycache__/x.cpython-314.pyc").write_bytes(b"x")

        changes = self.install()

        for install_dir in DEFAULT_SKILL_DIRS:
            link = self.home / install_dir / "session-run"
            self.assertFalse(link.is_symlink())
            self.assertIn(f"removed stale link: {link}", changes)
        self.assertTrue((self.home / ".claude/skills/asl").is_symlink())

    def run_main(self, *argv: str) -> tuple[int, str, str]:
        environ = {
            name: value
            for name, value in os.environ.items()
            if name not in ("CLAUDE_CONFIG_DIR", "ASL_CLAUDE_CONFIG_DIRS")
        }
        environ["PATH"] = str(self.home / ".local/bin")
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(install_links, "REPO_ROOT", self.repo),
            mock.patch.dict(os.environ, environ, clear=True),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = install_links.main(["--home", str(self.home), *argv])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_main_notes_a_skipped_leftover_directory(self) -> None:
        self.make_leftover("removed")

        code, _stdout, stderr = self.run_main("--dry-run")

        self.assertEqual(code, 0)
        self.assertIn("skipped skills/removed", stderr)
        self.assertIn("delete it", stderr)

    def test_main_names_sync_skills_for_a_missing_context_file(self) -> None:
        (self.home / ".claude/CLAUDE.md").write_text("x\n")
        (self.home / ".codex/AGENTS.md").write_text("x\n")

        with mock.patch.object(install_links.Path, "home", return_value=self.home):
            code, _stdout, stderr = self.run_main("--dry-run")

        self.assertEqual(code, 0)
        missing = self.home / ".copilot/copilot-instructions.md"
        self.assertIn(f"{missing} does not exist yet", stderr)
        self.assertIn("just sync-skills", stderr)
        self.assertNotIn("startup_context --home", stderr)
        self.assertNotIn("CLAUDE.md does not exist", stderr)
        self.assertNotIn("AGENTS.md does not exist", stderr)
        self.assertFalse(missing.exists(), "install.py never renders the card")

    def test_main_points_the_renderer_at_a_non_default_home(self) -> None:
        # `just sync-skills` renders into the real $HOME, never into --home.
        code, _stdout, stderr = self.run_main("--dry-run")

        self.assertEqual(code, 0)
        self.assertIn(
            f"python3 -m agent_session_loop.startup_context --home {self.home}",
            stderr,
        )
        self.assertNotIn("just sync-skills", stderr)
