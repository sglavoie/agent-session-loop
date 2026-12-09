# ruff: noqa: F401
"""Shared corpus fixtures for the `asl retro` tests."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_session_loop import (
    cli,
    cli_defaults,
    retro,
    retro_decisions,
    retro_match,
    retro_models,
)
from tests.support_plans import write_plan

#: The CLI reads the real clock, so the corpus is written relative to it too.
NOW = datetime.now(UTC).replace(microsecond=0)


def _at(days_ago: float, minutes: int = 0) -> str:
    return (NOW - timedelta(days=days_ago) + timedelta(minutes=minutes)).isoformat()


class _Corpus:
    """Writes plan state directories the way the runner's journal does."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._serial = 0

    def plan(self, name: str) -> _PlanJournal:
        digest = (name.encode("utf-8").hex() + "0" * 64)[:64]
        state_dir = self.root / digest
        state_dir.mkdir(parents=True, exist_ok=True)
        return _PlanJournal(state_dir / "events.jsonl", self)

    def serial(self) -> int:
        self._serial += 1
        return self._serial


class _PlanJournal:
    def __init__(self, path: Path, corpus: _Corpus) -> None:
        self.path = path
        self.corpus = corpus

    def event(self, event_name: str, created_at: str, **payload: Any) -> None:
        record = {"name": event_name, "created_at": created_at, "payload": payload}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")

    def check(
        self,
        *,
        cwd: str,
        argv: list[str],
        status: str,
        days_ago: float,
        duration: float = 10.0,
        reason: str | None = None,
        session: str = "1",
        name: str = "gate",
        run_id: str | None = None,
    ) -> str:
        serial = self.corpus.serial()
        run_id = run_id or f"run-{serial}"
        identity = {
            "run_id": run_id,
            "turn_index": serial,
            "session_id": session,
            "check_index": 0,
        }
        self.event(
            "verification_check_started",
            _at(days_ago),
            name=name,
            kind="command",
            argv=argv,
            cwd=cwd,
            **identity,
        )
        self.event(
            "verification_check_finished",
            _at(days_ago, 1),
            name=name,
            kind="command",
            status=status,
            duration_seconds=duration,
            failure_reason=reason if status == "fail" else None,
            finished_at=_at(days_ago, 1),
            **identity,
        )
        return run_id


def _check_pattern(report: retro_models.RetroReport, argv: list[str]) -> dict[str, Any]:
    for pattern in report.patterns:
        if pattern["family"] == "check" and pattern["key"]["argv"] == argv:
            return pattern
    raise AssertionError(f"no pattern for {argv}")


class RetroTestBase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.state_root = self.base / "state"
        self.state_root.mkdir()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.corpus = _Corpus(self.state_root)

    def collect(self, **kwargs: Any) -> retro_models.RetroReport:
        return retro.collect_retro(state_dir=self.state_root, now=NOW, **kwargs)


def _command_contract(name: str, argv: list[str], timeout: float = 3600) -> str:
    check = {"type": "command", "name": name, "argv": argv, "timeout_seconds": timeout}
    return "\n".join(
        [
            "## Completion Contract",
            "",
            "### Done when",
            "- done",
            "",
            "### Verify",
            "",
            "```json",
            json.dumps({"checks": [check]}),
            "```",
        ]
    )


class _MatchFixture(RetroTestBase):
    """A corpus with a flaky e2e gate, a slow build and a recurring pause."""

    def setUp(self) -> None:
        super().setUp()
        plan = self.corpus.plan("history")
        for index, status in enumerate(["fail", "fail", "pass", "fail"]):
            plan.check(
                cwd=str(self.repo),
                argv=["pnpm", "test:e2e"],
                status=status,
                duration=300.0,
                days_ago=6 - index,
            )
        for index in range(3):
            plan.check(
                cwd=str(self.repo),
                argv=["just", "build"],
                status="pass",
                duration=400.0,
                days_ago=6 - index,
            )
        for name in ("p1", "p2", "p3"):
            journal = self.corpus.plan(name)
            journal.check(cwd=str(self.repo), argv=["true"], status="pass", days_ago=2)
            journal.event("run_paused", _at(2), run_id=name, reason="blocked")
        self.plan_dir = self.base / "plan"

    def write(self, statuses: tuple[str, ...], contracts: dict[str, str]) -> None:
        write_plan(self.plan_dir, statuses, contracts_by_id=contracts)

    def match(
        self, decisions: dict[str, retro_decisions.Decision] | None = None, **kw: Any
    ) -> retro_match.PlanMatchReport:
        return retro_match.match_plan(
            self.plan_dir, self.repo, self.collect(), decisions or {}, **kw
        )
