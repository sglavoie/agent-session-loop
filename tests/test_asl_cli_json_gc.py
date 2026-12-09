"""Gc CLI tests."""

from __future__ import annotations

import io
import json
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from agent_session_loop import (
    cli,
    plans_files,
    retention,
    retention_projection,
    state,
)
from tests.support import (
    REPO_ROOT,
    write_plan,
)
from tests.support_asl_cli_json import JsonCliHelpers


class JsonGcCliTests(JsonCliHelpers, unittest.TestCase):
    """Gc CLI tests."""

    def test_gc_cli_refuses_a_missing_plan_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing-plan"
            state_dir = Path(tmp) / "state"

            def _gc(*extra: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "agent_session_loop",
                        "gc",
                        str(missing),
                        "--state-dir",
                        str(state_dir),
                        *extra,
                    ],
                    cwd=REPO_ROOT,
                    text=True,
                    capture_output=True,
                    check=False,
                )

            text = _gc()
            self.assertEqual(1, text.returncode)
            self.assertEqual("", text.stdout)
            self.assertIn("asl gc: plan directory does not exist", text.stderr)

            as_json = _gc("--json")
            self.assertEqual(1, as_json.returncode)
            payload = json.loads(as_json.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual("gc", payload["command"])
            self.assertIn("plan directory does not exist", payload["error"])
            self.assertEqual("plan-not-found", payload["reason"])
            self.assertEqual(str(missing), payload["plan_dir"])
            self.assertFalse(state_dir.exists())

    def test_gc_cli_refuses_a_directory_that_is_not_a_split_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            not_a_plan = Path(tmp) / "empty"
            not_a_plan.mkdir()
            state_dir = Path(tmp) / "state"

            def _gc(*extra: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "agent_session_loop",
                        "gc",
                        *extra,
                        "--state-dir",
                        str(state_dir),
                    ],
                    cwd=REPO_ROOT,
                    text=True,
                    capture_output=True,
                    check=False,
                )

            text = _gc(str(not_a_plan))
            self.assertEqual(1, text.returncode)
            self.assertIn("asl gc: missing context.md", text.stderr)

            as_json = _gc(str(not_a_plan), "--json")
            self.assertEqual(1, as_json.returncode)
            payload = json.loads(as_json.stdout)
            self.assertEqual(
                {"ok", "command", "reason", "error", "paused", "details", "plan_dir"},
                set(payload),
            )
            self.assertEqual("malformed-plan", payload["reason"])

            negative = _gc("--max-age-days", "-5", "--json")
            self.assertEqual(1, negative.returncode)
            payload = json.loads(negative.stdout)
            self.assertEqual("input-error", payload["reason"])
            self.assertEqual(
                "--max-age-days must be a finite, non-negative number; got '-5'",
                payload["error"],
            )
            self.assertFalse(payload["paused"])
            self.assertEqual({}, payload["details"])

            for value in ("nan", "inf"):
                with self.subTest(value=value):
                    refused = _gc("--max-age-days", value, "--json")
                    self.assertEqual(1, refused.returncode)
                    payload = json.loads(refused.stdout)
                    self.assertEqual("input-error", payload["reason"])

    def test_gc_cli_dry_run_then_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            state_dir = tmp_dir / "state"
            write_plan(plan_dir, ("pending",))
            old = self._write_gc_run(
                plan_dir=plan_dir,
                state_dir=state_dir,
                run_id="20260401T000000000000Z-11",
                days_ago=90,
                log_bytes=4096,
            )
            newest = self._write_gc_run(
                plan_dir=plan_dir,
                state_dir=state_dir,
                run_id="20260803T000000000000Z-22",
                days_ago=1,
                log_bytes=16,
            )

            def _run_gc(*extra: str) -> dict:
                completed = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "agent_session_loop",
                        "gc",
                        str(plan_dir),
                        "--state-dir",
                        str(state_dir),
                        "--json",
                        *extra,
                    ],
                    cwd=REPO_ROOT,
                    text=True,
                    capture_output=True,
                    check=True,
                )
                return json.loads(completed.stdout)

            dry = _run_gc("--dry-run")
            self.assertTrue(dry["ok"])
            self.assertEqual("gc", dry["command"])
            self.assertEqual("plan", dry["scope"])
            self.assertFalse(dry["applied"])
            self.assertEqual(1, dry["reclaimable_run_count"])
            self.assertGreaterEqual(dry["reclaimable_bytes"], 4096)
            self.assertEqual(0, dry["removed_run_count"])
            self.assertEqual(0, dry["reclaimed_bytes"])
            self.assertEqual(
                1,
                dry["retained_by_reason"][retention_projection.RETAIN_NEWEST_RUN][
                    "run_count"
                ],
            )
            self.assertEqual(
                dry["reclaimable_bytes"], dry["plans"][0]["reclaimable_bytes"]
            )
            self.assertTrue(old.is_dir())

            applied = _run_gc("--apply")
            self.assertTrue(applied["applied"])
            self.assertEqual(1, applied["removed_run_count"])
            self.assertEqual(dry["reclaimable_bytes"], applied["reclaimed_bytes"])
            self.assertEqual(0, applied["failed_removal_count"])
            self.assertFalse(old.exists())
            self.assertTrue(newest.is_dir())

    def test_gc_cli_corpus_scope_aggregates_and_refuses_locked_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            state_dir = tmp_dir / "state"
            sweepable = tmp_dir / "sweepable"
            locked = tmp_dir / "locked"
            write_plan(sweepable, ("pending",))
            write_plan(locked, ("pending",))
            for plan_dir in (sweepable, locked):
                self._write_gc_run(
                    plan_dir=plan_dir,
                    state_dir=state_dir,
                    run_id="20260401T000000000000Z-11",
                    days_ago=90,
                    log_bytes=2048,
                )
                self._write_gc_run(
                    plan_dir=plan_dir,
                    state_dir=state_dir,
                    run_id="20260803T000000000000Z-22",
                    days_ago=1,
                    log_bytes=16,
                )
            locked_state = state.plan_state_dir(locked, state_dir)
            (locked_state / state.LOCK_FILE_NAME).write_text(
                json.dumps(
                    {
                        "plan_dir": str(plans_files.canonicalize_path(locked)),
                        "created_at": "2026-08-01T00:00:00+00:00",
                        "pid": 4_242_424,
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )

            args = cli.build_parser().parse_args(
                ["gc", "--state-dir", str(state_dir), "--json"]
            )
            handler = cli.resolve_handler(args)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = handler(args)

            self.assertIs(retention.gc_from_args, handler)
            self.assertEqual(0, code)
            payload = json.loads(stdout.getvalue())
            self.assertEqual("corpus", payload["scope"])
            self.assertFalse(payload["applied"])
            self.assertEqual(2, payload["plan_count"])
            self.assertEqual(1, payload["reclaimable_run_count"])
            self.assertEqual(
                2,
                payload["retained_by_reason"][retention_projection.RETAIN_PLAN_LOCKED][
                    "run_count"
                ],
            )
            by_plan = {
                entry["plan_dir"]: entry["reclaimable_bytes"]
                for entry in payload["plans"]
            }
            self.assertEqual(0, by_plan[str(plans_files.canonicalize_path(locked))])
            self.assertEqual(
                payload["reclaimable_bytes"],
                by_plan[str(plans_files.canonicalize_path(sweepable))],
            )
            self.assertTrue(
                (
                    locked_state / state.RUNS_DIR_NAME / "20260401T000000000000Z-11"
                ).is_dir()
            )

    def test_gc_cli_preserves_a_dead_local_lock_in_both_scopes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            state_dir = tmp_dir / "state"
            plan_dir = tmp_dir / "dead-locked"
            write_plan(plan_dir, ("pending",))
            old = self._write_gc_run(
                plan_dir=plan_dir,
                state_dir=state_dir,
                run_id="20260401T000000000000Z-11",
                days_ago=90,
                log_bytes=2048,
            )
            self._write_gc_run(
                plan_dir=plan_dir,
                state_dir=state_dir,
                run_id="20260803T000000000000Z-22",
                days_ago=1,
                log_bytes=16,
            )
            # A pid this host can prove dead: the lock every other command
            # reclaims on sight, and the one `gc` has promised not to touch.
            lock_path = state.plan_state_dir(plan_dir, state_dir) / state.LOCK_FILE_NAME
            lock_path.write_text(
                json.dumps(
                    {
                        "plan_dir": str(plans_files.canonicalize_path(plan_dir)),
                        "created_at": "2026-08-01T00:00:00+00:00",
                        "pid": 4_242_424,
                        "hostname": socket.gethostname(),
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            lock_bytes = lock_path.read_bytes()

            def _gc(*argv: str) -> dict:
                args = cli.build_parser().parse_args(
                    ["gc", *argv, "--state-dir", str(state_dir), "--json"]
                )
                stdout = io.StringIO()
                with redirect_stdout(stdout):
                    self.assertEqual(0, cli.resolve_handler(args)(args))
                return json.loads(stdout.getvalue())

            def _decisions(payload: dict) -> list:
                entry = next(
                    plan
                    for plan in payload["plans"]
                    if plan["plan_dir"] == str(plans_files.canonicalize_path(plan_dir))
                )
                return [
                    (run["run_id"], run["reclaimable"], run["reason"])
                    for run in entry["runs"]
                ]

            corpus = _gc()
            self.assertEqual(lock_bytes, lock_path.read_bytes())
            plan = _gc(str(plan_dir))
            self.assertEqual(lock_bytes, lock_path.read_bytes())

            self.assertEqual(_decisions(corpus), _decisions(plan))
            self.assertEqual(
                {reason for _id, _reclaimable, reason in _decisions(plan)},
                {retention_projection.RETAIN_PLAN_LOCKED},
            )
            self.assertEqual(0, plan["reclaimable_run_count"])

            applied = _gc(str(plan_dir), "--apply")
            self.assertEqual(0, applied["removed_run_count"])
            self.assertEqual(lock_bytes, lock_path.read_bytes())
            self.assertTrue(old.is_dir())

    def test_gc_rejects_apply_together_with_dry_run(self) -> None:
        parser = cli.build_parser()
        stderr = io.StringIO()

        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            parser.parse_args(["gc", "--apply", "--dry-run"])

        self.assertEqual(2, raised.exception.code)


if __name__ == "__main__":
    unittest.main()
