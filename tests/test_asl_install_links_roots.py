"""The checkout installer: harness roots, dry runs and the interpreter wrapper."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import unittest

from .support_asl_install_links import (
    DEFAULT_SKILL_DIRS,
    NO_EXTRA_ROOTS,
    REPO_ROOT,
    InstallLinksCase,
    install_links,
)

ASL_TEST_PORTABLE = True


class InstallLinksRootsTests(InstallLinksCase):
    def test_skills_only_leaves_the_wrappers_alone(self) -> None:
        self.install(skills_only=True)

        self.assertFalse((self.home / ".local/bin/asl").exists())
        self.assertTrue((self.home / ".claude/skills/asl").is_symlink())

    def test_prunes_stale_links_however_their_target_is_spelled(self) -> None:
        # A stow-style relative target, a doubled separator, and an aliased
        # spelling of the checkout (the /tmp vs /private/tmp case) all name a
        # skill in this checkout that has gone.
        alias = self.root / "alias"
        alias.symlink_to(self.repo)
        skills = self.home / ".claude/skills"
        skills.mkdir()
        stale = {
            "relative": os.path.relpath(self.repo / "skills/gone-a", skills),
            "doubled": f"{self.repo}//skills/gone-b",
            "aliased": os.fspath(alias / "skills/gone-c"),
        }
        for name, target in stale.items():
            (skills / name).symlink_to(target)
        live = skills / "live-relative"
        live.symlink_to(os.path.relpath(self.repo / "skills/asl", skills))
        outside = skills / "outside"
        outside.symlink_to(os.path.relpath(self.root / "dotfiles/skills/x", skills))

        changes = self.install()

        for name in stale:
            self.assertFalse((skills / name).is_symlink(), name)
            self.assertIn(f"removed stale link: {skills / name}", changes)
        self.assertTrue(live.is_symlink(), "a live link is not stale")
        self.assertTrue(outside.is_symlink(), "a link outside the checkout stays")

    def test_dry_run_says_would_for_every_change(self) -> None:
        (self.home / ".claude/skills").mkdir()
        stale = self.home / ".claude/skills/gone"
        stale.symlink_to(self.repo / "skills/gone")

        changes = self.install(dry_run=True)

        self.assertTrue(all(change.startswith("would ") for change in changes), changes)
        self.assertIn(
            f"would link: {self.home / '.local/bin/asl'} -> "
            f"{self.repo / 'bin/.local/bin/asl'}",
            changes,
        )
        self.assertIn(f"would remove stale link: {stale}", changes)
        self.assertTrue(stale.is_symlink())
        self.assertFalse((self.home / ".claude/skills/asl").exists())

    def test_dry_run_touches_nothing(self) -> None:
        changes = self.install(dry_run=True)

        self.assertTrue(changes)
        self.assertFalse((self.home / ".local").exists())
        for install_dir in DEFAULT_SKILL_DIRS:
            self.assertFalse((self.home / install_dir).exists())

    def test_absent_harness_roots_are_skipped_and_never_created(self) -> None:
        (self.home / ".copilot").rmdir()
        (self.home / ".codex").rmdir()

        changes = self.install()

        self.assertTrue((self.home / ".claude/skills/asl").is_symlink())
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / ".copilot").exists())
        self.assertFalse((self.home / ".claude-personal").exists())
        self.assertFalse(any(".codex" in change for change in changes))

    def test_claude_profiles_join_through_the_environment(self) -> None:
        (self.home / ".claude-personal").mkdir()
        (self.home / ".claude-work").mkdir()
        env = {
            "CLAUDE_CONFIG_DIR": str(self.home / ".claude-personal"),
            "ASL_CLAUDE_CONFIG_DIRS": os.pathsep.join(
                ["~/.claude-work", "~/.claude-absent", "~/.claude-personal"]
            ),
        }

        self.install(env=env)

        for root in (".claude-personal", ".claude-work"):
            link = self.home / root / "skills/asl"
            self.assertEqual(os.readlink(link), os.fspath(self.repo / "skills/asl"))
        self.assertFalse((self.home / ".claude-absent").exists())
        discovery = install_links.discover_harness_roots(self.home, env)
        self.assertEqual(
            [root.relative for root in discovery.found],
            [".claude", ".claude-personal", ".claude-work", ".codex", ".copilot"],
        )
        self.assertIn(("~/.claude-absent", "not present"), discovery.skipped)
        self.assertIn("~/.claude-work (claude)", discovery.note())

    def test_a_root_outside_home_is_skipped(self) -> None:
        outside = self.root / "elsewhere/.claude-personal"
        outside.mkdir(parents=True)
        env = {"CLAUDE_CONFIG_DIR": str(outside)}

        discovery = install_links.discover_harness_roots(self.home, env)
        self.install(env=env)

        self.assertEqual(
            [root.relative for root in discovery.found],
            [".claude", ".codex", ".copilot"],
        )
        self.assertEqual(discovery.skipped[0][0], str(outside))
        self.assertFalse((outside / "skills").exists())

    def test_a_harness_root_symlinked_outside_home_is_skipped(self) -> None:
        outside = self.root / "elsewhere/codex"
        outside.mkdir(parents=True)
        (self.home / ".codex").rmdir()
        (self.home / ".codex").symlink_to(outside, target_is_directory=True)

        discovery = install_links.discover_harness_roots(self.home, NO_EXTRA_ROOTS)
        changes = self.install()

        self.assertNotIn(".codex", [root.relative for root in discovery.found])
        self.assertTrue(any(".codex" in path for path, _ in discovery.skipped))
        self.assertFalse((outside / "skills").exists())
        self.assertFalse(any(".codex" in change for change in changes))

    def test_nested_skills_symlink_outside_home_blocks_links_and_pruning(self) -> None:
        outside = self.root / "shared-skills"
        outside.mkdir()
        (self.home / ".codex/skills").symlink_to(outside, target_is_directory=True)
        stale = outside / "gone"
        stale.symlink_to(self.repo / "skills/gone")

        with self.assertRaises(install_links.InstallError) as raised:
            self.install()

        self.assertIn(
            f"{self.home / '.codex/skills'} resolves outside", str(raised.exception)
        )
        self.assertEqual(raised.exception.changes, [])
        self.assertTrue(stale.is_symlink())
        self.assertFalse((outside / "asl").exists())
        self.assertFalse((self.home / ".local").exists())

    def test_wrapper_parent_symlink_outside_home_blocks_relink(self) -> None:
        outside = self.root / "shared-bin"
        outside.mkdir()
        (self.home / ".local").mkdir()
        (self.home / ".local/bin").symlink_to(outside, target_is_directory=True)
        existing = outside / "asl"
        existing.symlink_to(self.root / "other-asl")

        with self.assertRaises(install_links.InstallError) as raised:
            self.install()

        self.assertIn(
            f"{self.home / '.local/bin'} resolves outside", str(raised.exception)
        )
        self.assertEqual(raised.exception.changes, [])
        self.assertEqual(os.readlink(existing), os.fspath(self.root / "other-asl"))
        self.assertFalse((self.home / ".claude/skills").exists())

    def test_a_child_name_starting_with_two_dots_is_inside_home(self) -> None:
        profile = self.home / "..claude-work"
        profile.mkdir()
        env = {"CLAUDE_CONFIG_DIR": str(profile)}

        discovery = install_links.discover_harness_roots(self.home, env)
        self.install(env=env)

        self.assertIn("..claude-work", [root.relative for root in discovery.found])
        self.assertTrue((profile / "skills/asl").is_symlink())

    def test_prune_leaves_unmanaged_roots_alone(self) -> None:
        stale = self.home / ".claude-personal/skills/gone"
        stale.parent.mkdir(parents=True)
        stale.symlink_to(self.repo / "skills/gone")

        self.install()

        self.assertTrue(stale.is_symlink())
        self.assertFalse((self.home / ".claude-personal/skills/asl").exists())


class WrapperInterpreterTests(unittest.TestCase):
    WRAPPER = REPO_ROOT / "bin/.local/bin/agent-session-loop"

    def test_wrapper_finds_python_on_path(self) -> None:
        first_line = self.WRAPPER.read_text(encoding="utf-8").splitlines()[0]

        self.assertEqual(first_line, "#!/usr/bin/env python3")

    def test_entry_points_parse_under_an_old_interpreter(self) -> None:
        # The guard can only report the version if the file reaches it.
        for path in (
            self.WRAPPER,
            REPO_ROOT / "install.py",
            REPO_ROOT / "agent_session_loop/__init__.py",
            REPO_ROOT / "agent_session_loop/__main__.py",
        ):
            ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 9))

    def test_package_import_on_old_interpreter_gets_a_readable_error(self) -> None:
        # ``install.py`` and the ``python -m agent_session_loop.<module>``
        # recipes reach the package without the wrapper, so the initializer
        # must refuse on its own.
        script = (
            "import runpy, sys\n"
            "sys.version_info = (3, 12, 0, 'final', 0)\n"
            f"runpy.run_path({str(REPO_ROOT / 'agent_session_loop/__init__.py')!r})\n"
        )

        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("asl requires Python 3.14+; found 3.12 at", result.stderr)

    def test_old_interpreter_gets_a_readable_error(self) -> None:
        script = (
            "import runpy, sys\n"
            "sys.version_info = (3, 12, 0, 'final', 0)\n"
            f"runpy.run_path({str(self.WRAPPER)!r}, run_name='__main__')\n"
        )

        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("asl requires Python 3.14+; found 3.12 at", result.stderr)
        self.assertIn(sys.executable, result.stderr)


if __name__ == "__main__":
    unittest.main()
