"""Mutable state one ``asl prepare`` run threads through its stages."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .prepare_corrections import CorrectionOutcome
from .prepare_results import (
    PrepareBlocker,
    PrepareResult,
    PrepareStep,
)
from .prepare_structure import _refresh_draft_readiness


@dataclass
class PrepareRun:
    """The authored plan plus the steps and blockers recorded so far."""

    plan_dir: Path
    source_path: str | None
    session_ids: tuple[str, ...]
    steps: list[PrepareStep]
    blockers: list[PrepareBlocker]
    resume_command: str
    workspace_summary: dict[str, Any] | None = field(default=None)

    def failed(
        self,
        reason: str,
        *,
        corrections: tuple[CorrectionOutcome, ...] = (),
        baseline_summary: dict[str, Any] | None = None,
    ) -> PrepareResult:
        _refresh_draft_readiness(self.plan_dir)
        return PrepareResult(
            ok=False,
            reason=reason,
            plan_dir=self.plan_dir,
            source_path=self.source_path,
            session_ids=self.session_ids,
            steps=tuple(self.steps),
            blockers=tuple(self.blockers),
            corrections=corrections,
            baseline=baseline_summary,
            resume_command=self.resume_command,
            workspace=self.workspace_summary,
        )
