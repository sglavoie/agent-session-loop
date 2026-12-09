"""Shared `asl contract-check` invocation helper for the CLI tests."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from agent_session_loop import (
    cli,
)


class ContractCheckCliBase(unittest.TestCase):
    """Runs `asl contract-check` in-process and parses its JSON."""

    def _run(self, plan_dir: Path, cwd: Path, *extra: str) -> tuple[int, dict]:
        args = cli.build_parser().parse_args(
            ["contract-check", str(plan_dir), "--cwd", str(cwd), "--json", *extra]
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.resolve_handler(args)(args)
        return code, json.loads(stdout.getvalue())
