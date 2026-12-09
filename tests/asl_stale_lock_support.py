"""Shared base for the stale lock reclamation tests."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from agent_session_loop import (
    plans_files,
    state,
    state_locks,
)
from tests.support import (
    write_plan,
)


class StaleLockBase(unittest.TestCase):
    """Plan lock fixture with a writable lock file and mutex bounds."""

    DEAD_PID = 2**30
    # Long enough that a competitor blocked on the mutex is unambiguous, short
    # enough to keep the suite fast. Both are bounds on correct behaviour, not
    # on scheduling: a serialized competitor never finishes sooner.
    RECLAIM_WINDOW_SECONDS = 0.5
    MUTEX_HOLD_SECONDS = 0.3
    # The real 5s bound only makes a contention test slow; the holder keeps the
    # claim until the call under test returns, so the wait always expires.
    CONTENDED_BOUND_SECONDS = 0.05

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.plan_dir = self.tmp / "plan"
        self.state_dir = self.tmp / "state"
        self.plan_dir.mkdir()
        write_plan(self.plan_dir, ("pending",))
        plan_state = state.plan_state_dir(self.plan_dir, self.state_dir)
        plan_state.mkdir(parents=True, exist_ok=True)
        self.lock_path = plan_state / state.LOCK_FILE_NAME

    def write_lock(
        self, *, pid: int, hostname: str | None, process_start: str | None = None
    ) -> None:
        payload: dict[str, object] = {
            "version": 1,
            "owner": "agent-session-loop",
            "pid": pid,
            "plan_dir": str(plans_files.canonicalize_path(self.plan_dir)),
            "created_at": "2026-07-30T22:50:34.651504+00:00",
        }
        if hostname is not None:
            payload["hostname"] = hostname
        if process_start is not None:
            payload["process_start"] = process_start
        self.lock_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    def read_lock_info(self) -> tuple[state.LockInfo, str]:
        buffer = io.StringIO()
        with redirect_stderr(buffer):
            lock_info = state_locks.read_lock_info(self.plan_dir, self.state_dir)
        assert lock_info is not None
        return lock_info, buffer.getvalue()
