"""Shared fixtures for the everyday-surfaces test modules."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    events,
    plans_files,
)
from tests.support import write_plan

ASL_TEST_PORTABLE = True

ASL_TEST_SHARDS = ()

NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


def _titled_plan(plan_dir: Path, title: str, statuses: tuple[str, ...]) -> Path:
    write_plan(plan_dir, statuses)
    (plan_dir / "manifest.md").write_text(f"# {title}\n", encoding="utf-8")
    return plans_files.canonicalize_path(plan_dir)


def _register(state_dir: Path, plan_dir: Path, **fields: Any) -> Path:
    """Record ``plan_dir`` (and any run fields) as a plan's ``state.json``."""
    canonical = plans_files.canonicalize_path(plan_dir)
    entry = state_dir / plans_files.path_sha256(canonical)
    entry.mkdir(parents=True, exist_ok=True)
    (entry / events.STATE_FILE_NAME).write_text(
        json.dumps({"plan_dir": str(canonical), **fields}, sort_keys=True),
        encoding="utf-8",
    )
    return entry


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = plans_files.canonicalize_path(tmp.name)
        self.state_dir = self.tmp / "state"
        self.state_dir.mkdir()
        # Discovery must see this case's plans only, never the developer's.
        patcher = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.tmp / "home"),
                "XDG_DATA_HOME": str(self.tmp / "data"),
                "XDG_CONFIG_HOME": str(self.tmp / "config"),
                "XDG_STATE_HOME": str(self.tmp / "xdg-state"),
                "TMPDIR": str(self.tmp / "tmp"),
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("AGENT_PLANS_DIR", None)
