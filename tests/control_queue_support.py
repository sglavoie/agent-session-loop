"""Shared fixture for the control-queue test modules."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import control_queue


class ControlQueueTestsBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.plan_dir = self.tmp / "plan"
        self.state_dir = self.tmp / "state"
        self.plan_dir.mkdir()
        (self.plan_dir / "manifest.md").write_text("# m\n", encoding="utf-8")
        (self.plan_dir / "context.md").write_text("# c\n", encoding="utf-8")
        (self.plan_dir / "session-1.md").write_text(
            "## Handoff\n\n- **Status**: pending\n",
            encoding="utf-8",
        )

    def queue_path(self) -> Path:
        return control_queue.queue_path_for_plan(self.plan_dir, self.state_dir)
