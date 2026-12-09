"""Spark probe lifecycle, model availability, and fallback tests."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    cli,
    model_availability,
    plans_snapshot,
    prepare_models,
    retry_hints,
    run_selection,
    runner,
    spark_status,
    state_status,
)
from tests.support import (
    _validator_payload,
    init_git_repo,
    install_fake_codex,
    patched_env,
    write_plan,
)

ASL_TEST_LANE = "integration"

_SILENT_APP_SERVER = """#!{python}
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open({pid_path!r}, "w") as handle:
    handle.write(str(child.pid))
sys.stdin.read()
import time
time.sleep(60)
"""


class SparkProbeLifecycleTests(unittest.TestCase):
    """The probe leaves no process and no open pipe behind."""

    def test_a_silent_app_server_and_its_children_are_ended(self) -> None:
        import gc
        import signal
        import sys
        import time
        import warnings

        with tempfile.TemporaryDirectory() as tmp:
            pid_path = Path(tmp) / "grandchild.pid"
            script = Path(tmp) / "codex"
            script.write_text(
                _SILENT_APP_SERVER.format(
                    python=sys.executable, pid_path=str(pid_path)
                ),
                encoding="utf-8",
            )
            script.chmod(0o755)

            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", ResourceWarning)
                status = spark_status.read_status(executable=str(script), timeout=1.0)
                gc.collect()

            self.assertEqual("rate-limit-read-timeout", status.reason)
            self.assertEqual(
                [],
                [w for w in caught if issubclass(w.category, ResourceWarning)],
            )
            grandchild = int(pid_path.read_text(encoding="utf-8"))
            self.addCleanup(self._reap_stray, grandchild, signal.SIGKILL)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and self._alive(grandchild):
                time.sleep(0.05)
            self.assertFalse(
                self._alive(grandchild),
                "the app-server's own child was left running",
            )

    @staticmethod
    def _alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    @staticmethod
    def _reap_stray(pid: int, signum: int) -> None:
        with contextlib.suppress(OSError):
            os.kill(pid, signum)


class ModelAvailabilityTests(unittest.TestCase):
    def test_live_block_and_early_reset_reconcile_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = run_selection.SPARK_MODEL
            blocked = spark_status.SparkStatus(
                "blocked", "window-exhausted", "2100-01-01T01:00:00Z"
            )
            result = model_availability.reconcile_live(
                root, model, blocked, run_id="run-1"
            )
            self.assertFalse(result.available)
            self.assertEqual(blocked.retry_at, result.retry_at)
            unknown = spark_status.SparkStatus("unknown", "rate-limit-read-failed")
            self.assertFalse(
                model_availability.reconcile_live(
                    root, model, unknown, run_id="run-1"
                ).available
            )
            self.assertTrue(
                model_availability.reconcile_live(
                    root / "fresh", model, unknown, run_id="run-2"
                ).available
            )
            available = spark_status.SparkStatus("available", "rate-limit-available")
            self.assertTrue(
                model_availability.reconcile_live(
                    root, model, available, run_id="run-1"
                ).available
            )
            self.assertTrue(model_availability.availability(root, model).available)

    def test_provider_dated_retry_hint_uses_local_timezone(self) -> None:
        hint = retry_hints.extract_retry_hint(
            "You've hit your usage limit. Try again at Sep 19th, 2026 3:33 PM."
        )
        self.assertEqual("Sep 19th, 2026 3:33 PM", hint)
        expected = (
            datetime(2026, 9, 19, 15, 33)
            .astimezone()
            .astimezone(UTC)
            .isoformat()
            .replace("+00:00", "Z")
        )
        self.assertEqual(expected, retry_hints.normalized_retry_at(hint))

    def test_cooldown_is_shared_and_expires(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 8, 14, 12, tzinfo=UTC)
            recorded = model_availability.suppress_until(
                root,
                run_selection.SPARK_MODEL,
                reason="quota-exhausted",
                retry_hint="3600",
                run_id="run-1",
                now=now,
            )
            self.assertIsNotNone(recorded)
            self.assertFalse(
                model_availability.availability(
                    root, run_selection.SPARK_MODEL, now=now + timedelta(minutes=30)
                ).available
            )
            self.assertTrue(
                model_availability.availability(
                    root, run_selection.SPARK_MODEL, now=now + timedelta(hours=2)
                ).available
            )

    def test_corrupt_ledger_routes_baseline_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / model_availability.LEDGER_FILENAME).write_text(
                "{", encoding="utf-8"
            )
            availability = model_availability.availability(
                root, run_selection.SPARK_MODEL
            )
            self.assertFalse(availability.available)
            self.assertEqual("ledger-unreadable", availability.reason)
            self.assertIsNotNone(availability.warning)

    def test_concurrent_updates_preserve_both_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = datetime(2026, 8, 14, 12, tzinfo=UTC)
            threads = [
                threading.Thread(
                    target=model_availability.suppress_until,
                    args=(root, model),
                    kwargs={
                        "reason": "quota-exhausted",
                        "retry_hint": "3600",
                        "run_id": model,
                        "now": now,
                    },
                )
                for model in ("spark-a", "spark-b")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            payload = json.loads(
                (root / model_availability.LEDGER_FILENAME).read_text(encoding="utf-8")
            )
            self.assertEqual({"spark-a", "spark-b"}, set(payload["models"]))


class SparkFallbackIntegrationTests(unittest.TestCase):
    def test_live_early_reset_routes_next_eligible_turn_to_spark(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            init_git_repo(root)
            plan_dir = root / "plan"
            state_root = root / "state"
            write_plan(plan_dir, ("pending", "pending"))
            validation_payload = _validator_payload(
                spark={"eligible": True, "reason": "small explicit fixture session"}
            )
            second = dict(validation_payload["sessions"][0])
            second["session_id"] = "2"
            validation_payload["sessions"].append(second)
            (plan_dir / prepare_models.PREPARE_VALIDATION_FILENAME).write_text(
                json.dumps(validation_payload), encoding="utf-8"
            )
            install_fake_codex(root)
            argv = [
                "run",
                str(plan_dir),
                "--cwd",
                str(root),
                "--state-dir",
                str(state_root),
                "--harness-model",
                "gpt-baseline",
                "--spark",
                "--allow-not-loop-ready",
                "--no-supervisor-audit",
                "--no-mailbox",
                "--json",
            ]
            args = cli.build_parser().parse_args(argv)
            output = io.StringIO()
            live = [
                spark_status.SparkStatus(
                    "blocked", "window-exhausted", "2026-09-19T21:40:00Z"
                ),
                spark_status.SparkStatus("available", "rate-limit-available"),
            ]
            with (
                patched_env(
                    PATH=f"{root}:{os.environ.get('PATH', '')}",
                    FAKE_CODEX_MODE="success",
                ),
                mock.patch.object(
                    spark_status, "read_status", side_effect=live
                ) as probe,
                redirect_stdout(output),
            ):
                code = runner.run_from_args(args, run_argv=argv)
            payload = json.loads(output.getvalue())
            self.assertEqual(0, code)
            self.assertEqual(2, probe.call_count)
            self.assertEqual(
                ["gpt-baseline", run_selection.SPARK_MODEL],
                [turn["model"] for turn in payload["turns"]],
            )
            self.assertTrue(
                model_availability.availability(
                    state_root, run_selection.SPARK_MODEL
                ).available
            )

    def test_quota_failure_retries_same_pending_session_on_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            init_git_repo(root)
            plan_dir = root / "plan"
            state_root = root / "state"
            write_plan(plan_dir, ("pending",))
            validation_payload = _validator_payload()
            validation_payload["sessions"][0]["spark"] = {
                "eligible": True,
                "reason": "small explicit fixture session",
            }
            (plan_dir / prepare_models.PREPARE_VALIDATION_FILENAME).write_text(
                json.dumps(validation_payload), encoding="utf-8"
            )
            install_fake_codex(root)
            argv = [
                "run",
                str(plan_dir),
                "--cwd",
                str(root),
                "--state-dir",
                str(state_root),
                "--harness-model",
                "gpt-baseline",
                "--spark",
                "--allow-not-loop-ready",
                "--no-supervisor-audit",
                "--no-mailbox",
                "--json",
            ]
            args = cli.build_parser().parse_args(argv)
            output = io.StringIO()
            with (
                patched_env(
                    PATH=f"{root}:{os.environ.get('PATH', '')}",
                    FAKE_CODEX_MODE="success",
                    FAKE_CODEX_SPARK_FAILURE="quota",
                ),
                mock.patch.object(
                    spark_status,
                    "read_status",
                    return_value=spark_status.SparkStatus(
                        "available", "rate-limit-available"
                    ),
                ),
                redirect_stdout(output),
            ):
                code = runner.run_from_args(args, run_argv=argv)

            payload = json.loads(output.getvalue())
            self.assertEqual(0, code)
            self.assertEqual("all-complete", payload["reason"])
            self.assertEqual(2, len(payload["turns"]))
            self.assertEqual(run_selection.SPARK_MODEL, payload["turns"][0]["model"])
            self.assertEqual("gpt-baseline", payload["turns"][1]["model"])
            self.assertEqual(
                "quota-exhausted",
                payload["turns"][0]["spark_route"]["fallback_reason"],
            )
            status = state_status.status_payload(
                plans_snapshot.inspect_plan(plan_dir), state_root
            )
            self.assertEqual("complete", status["sessions"][0]["status"])
