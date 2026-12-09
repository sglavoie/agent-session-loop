"""Shared fixture for the review verdict command test modules."""

import argparse
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from agent_session_loop import review
from tests.support import _structured_review_finding


class ReviewVerdictFixture(unittest.TestCase):
    """Artifact, review-writing and command-running helpers."""

    def _artifact(self, **overrides: object) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "version": review.REVIEW_ARTIFACT_VERSION,
            "outcome": "findings",
            "findings": [_structured_review_finding()],
        }
        payload.update(overrides)
        return payload

    def _write_review(
        self, plan_dir: Path, body: str, artifact: dict | None = None
    ) -> None:
        (plan_dir / review.FINAL_REVIEW_FILENAME).write_text(body, encoding="utf-8")
        if artifact is not None:
            (plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME).write_text(
                json.dumps(artifact), encoding="utf-8"
            )

    def _run_from_args(self, plan_dir: Path, state_dir: Path) -> tuple[int, dict]:
        args = argparse.Namespace(
            plan_dir=str(plan_dir), state_dir=str(state_dir), json=True
        )
        out = io.StringIO()
        with redirect_stdout(out):
            code = review.review_verdict_from_args(args)
        return code, json.loads(out.getvalue())
