"""Shared fixtures for the installer link tests."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The harness roots a stock machine with every harness installed carries.
DEFAULT_SKILL_DIRS = (".claude/skills", ".codex/skills", ".copilot/skills")

#: An environment that names no extra Claude root, so an ambient
#: ``CLAUDE_CONFIG_DIR`` on the developer's machine cannot leak in.
NO_EXTRA_ROOTS: dict[str, str] = {}

_spec = importlib.util.spec_from_file_location("asl_install", REPO_ROOT / "install.py")
assert _spec is not None and _spec.loader is not None
install_links = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(install_links)


class InstallLinksCase(unittest.TestCase):
    """Scratch home and checkout shared by the installer test modules."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.repo = self.root / "repo"
        for name in install_links.WRAPPERS:
            wrapper = self.repo / "bin/.local/bin" / name
            wrapper.parent.mkdir(parents=True, exist_ok=True)
            wrapper.write_text("#!/bin/sh\n", encoding="utf-8")
        for name in ("asl", "session-run"):
            (self.repo / "skills" / name).mkdir(parents=True)
            (self.repo / "skills" / name / "SKILL.md").write_text("x\n")
        (self.repo / "skills/references").mkdir()
        for root in (".claude", ".codex", ".copilot"):
            (self.home / root).mkdir(parents=True)

    def install(self, env: dict[str, str] | None = None, **kwargs: bool) -> list[str]:
        return install_links.install(
            self.home,
            self.repo,
            env=NO_EXTRA_ROOTS if env is None else env,
            **kwargs,
        )
