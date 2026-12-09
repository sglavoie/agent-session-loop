"""Shared field allowlists and base case for the CLI trace tests."""

from __future__ import annotations

import argparse
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import cli, cli_trace, config

ALLOWED_START_FIELDS = frozenset(
    {
        "schema_version",
        "event",
        "invocation_id",
        "timestamp",
        "pid",
        "command_path",
        "options",
        "help_depth",
        "harness",
        "origin",
    }
)
ALLOWED_END_FIELDS = ALLOWED_START_FIELDS | {
    "exit_code",
    "outcome",
    "reason",
    "duration_ms",
    "exception_type",
    "exception_site",
}


def _handler(code: int):
    def handler(_args: argparse.Namespace) -> int:
        return code

    return handler


class CliTraceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_path = Path(tmp.name)
        patcher = mock.patch.dict(
            os.environ,
            {
                cli_trace.TRACE_ENV_VAR: "1",
                "XDG_STATE_HOME": str(self.tmp_path / "state"),
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        # The origin marker is inherited, so a suite launched by autopilot or
        # by a plan launch would otherwise see its launcher's origin instead of
        # `direct`. Drop it for the same reason the trace root is redirected:
        # these cases assert what the CLI records, not who ran the tests.
        # `patch.dict` restores the whole mapping, so the removal is undone too.
        os.environ.pop(cli_trace.ORIGIN_ENV_VAR, None)
        self.root = config.default_state_root()

    def corpus(self, root: Path | None = None) -> cli_trace.TraceCorpus:
        return cli_trace.read_corpus(self.root if root is None else root)

    def records(self, root: Path | None = None) -> list[dict[str, Any]]:
        return self.corpus(root).records

    def run_main(self, argv: list[str], handler) -> int:
        with mock.patch.object(cli, "resolve_handler", return_value=handler):
            return cli.main(argv)

    def today_file(self, root: Path | None = None) -> Path:
        base = self.root if root is None else root
        return base / cli_trace.trace_file_name(datetime.now(UTC).date())

    def assert_pair(self, records: list[dict[str, Any]]) -> tuple[dict, dict]:
        self.assertEqual(2, len(records), records)
        start, end = records
        self.assertEqual(cli_trace.EVENT_START, start["event"])
        self.assertEqual(cli_trace.EVENT_END, end["event"])
        self.assertEqual(start["invocation_id"], end["invocation_id"])
        self.assertLessEqual(set(start), ALLOWED_START_FIELDS)
        self.assertLessEqual(set(end), ALLOWED_END_FIELDS)
        return start, end
