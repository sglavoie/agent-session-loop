"""Shared fixtures for the parallel verification tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    contracts,
    plans_session_ids,
)


class ParallelVerificationBase(unittest.TestCase):
    """Temporary repository root and contract builder for parallel recipes."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo_root = Path(self._tmp.name)
        self.session_id = plans_session_ids.parse_session_id("1")

    def _contract(
        self,
        checks: tuple[contracts.VerificationCheck, ...],
        *,
        parallel: bool,
    ) -> contracts.CompletionContract:
        return contracts.CompletionContract(
            session_id=self.session_id,
            done_when=("done",),
            verify=contracts.VerifyRecipe(checks=checks, parallel=parallel),
        )
