# mypy: ignore-errors
import contextlib
import io
import stat
from unittest import mock

from .asl_startup_context_support import *


class RendererFixture(unittest.TestCase):
    def build_repo(self, temp_dir: str) -> Path:
        repo_root = Path(temp_dir) / "repo"
        for root in HARNESS_ROOT_DIRS:
            (repo_root / root).mkdir(parents=True)
        codex = repo_root / ".codex/AGENTS.md"
        codex.write_text(CODEX_DEFAULTS, encoding="utf-8")
        (repo_root / ".claude/CLAUDE.md").write_text(CLAUDE_DEFAULTS, encoding="utf-8")
        return repo_root
