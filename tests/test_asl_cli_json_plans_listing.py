"""JSON/text CLI tests for status, plans listing and stale filters."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from agent_session_loop import config, formatting, harnesses, plans_files
from tests.support import (
    REPO_ROOT,
    patched_env,
    write_plan,
)
from tests.support_asl_cli_json import JsonCliHelpers


class JsonPlansListingCliTests(JsonCliHelpers, unittest.TestCase):
    """JSON/text CLI tests for status, plans listing and stale filters."""

    def test_status_and_dry_run_json_outputs_include_contract_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            state_dir = tmp_dir / "state"
            write_plan(plan_dir, ("pending",))

            status_completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "agent_session_loop",
                    "status",
                    str(plan_dir),
                    "--state-dir",
                    str(state_dir),
                    "--json",
                ],
                cwd=REPO_ROOT,
                text=True,
                capture_output=True,
                check=True,
            )
            status_payload = json.loads(status_completed.stdout)
            self.assertTrue(status_payload["ok"])
            self.assertEqual("status", status_payload["command"])
            self.assertEqual(1, status_payload["next_pending"])
            self.assertEqual("1", status_payload["next_pending_id"])
            self.assertEqual("1", status_payload["sessions"][0]["id"])
            self.assertEqual(1, status_payload["sessions"][0]["number"])
            self.assertTrue(status_payload["state_path"].endswith("/state.json"))
            self.assertTrue(status_payload["events_path"].endswith("/events.jsonl"))

            env = os.environ.copy()
            env["XDG_CONFIG_HOME"] = str(tmp_dir / "config")
            env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
            run_completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "agent_session_loop",
                    "run",
                    str(plan_dir),
                    "--cwd",
                    str(REPO_ROOT),
                    "--state-dir",
                    str(state_dir),
                    "--dry-run",
                    "--json",
                    "--harness-model",
                    "gpt-5",
                    "--effort",
                    "high",
                ],
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            run_payload = json.loads(run_completed.stdout)
            self.assertTrue(run_payload["ok"])
            self.assertEqual("run", run_payload["command"])
            self.assertEqual({}, run_payload["details"])
            self.assertEqual("dry-run", run_payload["reason"])
            self.assertIn("harness_config", run_payload)
            self.assertEqual("gpt-5", run_payload["model"])
            self.assertEqual(config.MODEL_SOURCE_FLAG, run_payload["model_source"])
            self.assertEqual("high", run_payload["effort"])
            self.assertEqual(config.EFFORT_SOURCE_FLAG, run_payload["effort_source"])
            self.assertEqual(1, run_payload["planned"]["next_pending"])
            self.assertEqual("1", run_payload["planned"]["next_pending_id"])
            self.assertEqual("1", run_payload["initial_snapshot"]["next_pending_id"])
            planned = run_payload["planned"]
            invocation = planned["invocation"]
            self.assertEqual("gpt-5", planned["model"])
            self.assertEqual(config.MODEL_SOURCE_FLAG, planned["model_source"])
            self.assertEqual("high", planned["effort"])
            self.assertEqual(config.EFFORT_SOURCE_FLAG, planned["effort_source"])
            self.assertEqual("gpt-5", invocation["model"])
            self.assertEqual(config.MODEL_SOURCE_FLAG, invocation["model_source"])
            self.assertEqual("high", invocation["effort"])
            self.assertEqual(config.EFFORT_SOURCE_FLAG, invocation["effort_source"])
            # Codex plans its turn over the app-server, so the access profile
            # and the model selection are read off the turn plan, not argv.
            self.assertEqual(harnesses.TRANSPORT_APP_SERVER, invocation["transport"])
            thread_params = invocation["turn_plan"]["thread_params"]
            self.assertEqual("danger-full-access", thread_params["sandbox"])
            self.assertNotIn("config", thread_params)
            self.assertEqual("gpt-5", thread_params["model"])
            self.assertEqual("high", invocation["turn_plan"]["turn_params"]["effort"])
            self.assertTrue(run_payload["state_path"].endswith("/state.json"))
            self.assertTrue(run_payload["events_path"].endswith("/events.jsonl"))

    def test_plans_cli_text_and_json_shapes_with_readiness_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            data_home = tmp_dir / "data"
            share_root = data_home / "agent-plans"
            share_root.mkdir(parents=True)
            (tmp_dir / "config").mkdir()
            (tmp_dir / "tmp").mkdir()
            (tmp_dir / "home").mkdir()

            reviewed = share_root / "reviewed-plan"
            draft = share_root / "draft-plan"
            write_plan(reviewed, ("pending",))
            write_plan(draft, ("pending",))
            self._write_readiness(
                reviewed,
                state_value="reviewed",
                checked_at="2026-07-01T00:00:00+00:00",
            )
            self._write_readiness(
                draft,
                state_value="draft",
                checked_at="2026-07-02T00:00:00+00:00",
            )

            with patched_env(
                HOME=str(tmp_dir / "home"),
                XDG_CONFIG_HOME=str(tmp_dir / "config"),
                XDG_DATA_HOME=str(data_home),
                TMPDIR=str(tmp_dir / "tmp"),
            ):
                text_code, text_stdout, text_stderr = self._run_plans(
                    "--readiness",
                    "reviewed",
                )
                json_code, json_stdout, json_stderr = self._run_plans(
                    "--readiness",
                    "reviewed",
                    "--json",
                )

            self.assertEqual(0, text_code, text_stderr)
            self.assertEqual("", text_stderr)
            self.assertIn(f"- {plans_files.canonicalize_path(reviewed)}", text_stdout)
            self.assertIn("  state: ready", text_stdout)
            self.assertIn("  run state: absent", text_stdout)
            self.assertIn("  readiness: reviewed", text_stdout)
            self.assertNotIn(str(plans_files.canonicalize_path(draft)), text_stdout)

            self.assertEqual(0, json_code, json_stderr)
            self.assertEqual("", json_stderr)
            payload = json.loads(json_stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual("plans", payload["command"])
            self.assertEqual(
                {
                    "never_run": False,
                    "readiness": "reviewed",
                    "stale_days": None,
                },
                payload["filters"],
            )
            self.assertEqual(1, payload["plan_count"])
            self.assertEqual(
                str(plans_files.canonicalize_path(reviewed)),
                payload["plans"][0]["plan_dir"],
            )
            self.assertEqual("ready", payload["plans"][0]["primary_state"])
            self.assertEqual("reviewed", payload["plans"][0]["readiness"]["state"])

    def test_plans_text_shows_a_never_run_plan_s_activity_without_a_filter(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            data_home = tmp_dir / "data"
            share_root = data_home / "agent-plans"
            share_root.mkdir(parents=True)
            for name in ("config", "tmp", "home"):
                (tmp_dir / name).mkdir()
            plan_dir = share_root / "plan"
            write_plan(plan_dir, ("pending",))
            self._write_readiness(
                plan_dir,
                state_value="reviewed",
                checked_at="2026-07-01T00:00:00+00:00",
            )
            with patched_env(
                HOME=str(tmp_dir / "home"),
                XDG_CONFIG_HOME=str(tmp_dir / "config"),
                XDG_DATA_HOME=str(data_home),
                TMPDIR=str(tmp_dir / "tmp"),
            ):
                code, stdout, stderr = self._run_plans(
                    "--state-dir", str(tmp_dir / "state")
                )
            self.assertEqual(0, code, stderr)
            # Local time with its offset, then the age: the reader's clock,
            # never a bare UTC stamp.
            moment = datetime(2026, 7, 1, tzinfo=UTC)
            self.assertIn(
                f"  activity: {formatting.format_local_timestamp(moment)} (", stdout
            )
            self.assertIn("d ago)", stdout)
            self.assertIn("  title: Manifest", stdout)
