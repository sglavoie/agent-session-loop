"""Dry-run mailbox activation, compact-state and gc CLI tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    mailbox_appenders,
    run_prompts,
    state,
)
from tests.support import (
    REPO_ROOT,
    write_plan,
)
from tests.support_asl_cli_json import JsonCliHelpers


class JsonStateMaintenanceCliTests(JsonCliHelpers, unittest.TestCase):
    """Dry-run mailbox activation, compact-state and gc CLI tests."""

    def test_dry_run_reports_mailbox_activation_and_opt_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan with spaces"
            state_dir = tmp_dir / "state with spaces"
            write_plan(plan_dir, ("pending",))
            mailbox_appenders.append_guidance(
                plan_dir,
                "Prefer the smaller implementation.",
                state_dir=state_dir,
            )
            env = os.environ.copy()
            env["XDG_CONFIG_HOME"] = str(tmp_dir / "config")
            env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
            base_argv = [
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
            ]

            active_result = subprocess.run(
                base_argv,
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            disabled_result = subprocess.run(
                [*base_argv, "--no-mailbox"],
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )

            active = json.loads(active_result.stdout)
            disabled = json.loads(disabled_result.stdout)
            self.assertTrue(active["planned"]["mailbox_enabled"])
            self.assertEqual(
                "mailbox-present",
                active["planned"]["mailbox_activation"]["reason"],
            )
            self.assertFalse(active["run_config"]["no_mailbox"])
            self.assertFalse(active["planned"]["no_mailbox"])
            self.assertIn(
                run_prompts.MAILBOX_PROTOCOL_HEADING,
                active["planned"]["prompt"],
            )
            self.assertFalse(disabled["planned"]["mailbox_enabled"])
            self.assertEqual(
                "disabled-by-flag",
                disabled["planned"]["mailbox_activation"]["reason"],
            )
            self.assertTrue(disabled["run_config"]["no_mailbox"])
            self.assertTrue(disabled["planned"]["no_mailbox"])
            self.assertEqual(
                run_prompts.build_session_prompt("codex", plan_dir),
                disabled["planned"]["prompt"],
            )

    def test_compact_state_cli_dry_run_then_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            state_dir = tmp_dir / "state"
            write_plan(plan_dir, ("pending",))
            plan_state = state.plan_state_dir(plan_dir, state_dir)
            plan_state.mkdir(parents=True, exist_ok=True)
            big = "X" * 40000
            turn = {
                "session_id": "1",
                "turn_index": 1,
                "before": {"counts": {"pending": 1}, "sessions": [{"id": "1"}]},
                "verification": {
                    "checks": [
                        {"name": "c1", "status": "fail", "stdout": big, "stderr": ""}
                    ]
                },
            }
            state_path = plan_state / "state.json"
            state_path.write_text(
                json.dumps({"run_id": "r", "turns": [turn]}, sort_keys=True),
                encoding="utf-8",
            )
            before = state_path.read_bytes()

            def _run_compact(*extra: str) -> dict:
                completed = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "agent_session_loop",
                        "compact-state",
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

            dry = _run_compact()
            self.assertTrue(dry["ok"])
            self.assertEqual("compact-state", dry["command"])
            self.assertFalse(dry["applied"])
            self.assertGreater(dry["projected_bytes_reclaimed"], 0)
            self.assertEqual(0, dry["actual_bytes_reclaimed"])
            self.assertEqual(before, state_path.read_bytes())

            applied = _run_compact("--apply")
            self.assertTrue(applied["applied"])
            self.assertGreater(applied["actual_bytes_reclaimed"], 0)
            payload = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(2, payload["version"])
            self.assertNotIn("stdout", payload["turns"][0]["verification"]["checks"][0])

    def test_compact_state_cli_refuses_a_missing_plan_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing-plan"
            state_dir = Path(tmp) / "state"

            def _compact(*extra: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "agent_session_loop",
                        "compact-state",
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

            text = _compact()
            self.assertEqual(1, text.returncode)
            self.assertEqual("", text.stdout)
            self.assertIn(
                "asl compact-state: plan directory does not exist", text.stderr
            )

            as_json = _compact("--json")
            self.assertEqual(1, as_json.returncode)
            payload = json.loads(as_json.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual("compact-state", payload["command"])
            self.assertIn("plan directory does not exist", payload["error"])
            # The common error envelope, so a script branches on `reason`
            # here the way it does for every other plan-scoped command.
            self.assertEqual("plan-not-found", payload["reason"])
            self.assertIs(False, payload["paused"])
            self.assertEqual({}, payload["details"])
            self.assertEqual(str(missing), payload["plan_reference"])
            self.assertFalse(state_dir.exists())


if __name__ == "__main__":
    unittest.main()
