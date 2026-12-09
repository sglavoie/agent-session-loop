"""Subprocess end-to-end base case for the reply flow test modules."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_session_loop import (
    config,
    events,
    mailbox_appenders,
    mailbox_leases,
    state,
)
from agent_session_loop import run_coordination_constants as wait_budgets
from tests.reply_flow_constants import (
    LOOP_RUN_TIMEOUT_SECONDS,
    QUESTION_PUBLISH_TIMEOUT_SECONDS,
)
from tests.support import (
    REPO_ROOT,
    _contract_block,
    init_git_repo,
    install_fake_codex,
    write_plan,
)


class EndToEndReplyResumeCase(unittest.TestCase):
    """Subprocess coverage for paused replies and live mailbox resolutions.

    Unit tests already cover empty-reply, no-paused-run, reply-context-mismatch,
    storage races, and runner wait mechanics. These tests exercise the public
    CLI through ``python -m agent_session_loop`` so runner state, mailbox
    ownership, fake harness prompts, and persisted artifacts compose correctly
    at the process boundary the docs describe.
    """

    REPLY_TEXT = "1a, 2b, 3a"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name).resolve()
        self.plan_dir = self.tmp_path / "plan"
        self.state_dir = self.tmp_path / "state"
        self.repo_root = self.tmp_path / "repo"
        self.config_home = self.tmp_path / "config"
        init_git_repo(self.repo_root)
        self.fake_codex = install_fake_codex(self.tmp_path)
        config_path = self.config_home / config.APP_NAME / config.HARNESS_CONFIG_NAME
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            json.dumps({"codex": {"executable": str(self.fake_codex)}}),
            encoding="utf-8",
        )

    def _write_plan(
        self,
        statuses: tuple[str, ...] = ("pending",),
        *,
        contracts_by_id: dict[str, str] | None = None,
    ) -> None:
        if contracts_by_id is None:
            contracts_by_id = {
                str(index): _contract_block(
                    '{"type": "file_exists", "path": "README.md", '
                    f'"name": "readme-{index}"}}',
                    session=str(index),
                )
                for index in range(1, len(statuses) + 1)
            }
        write_plan(self.plan_dir, statuses, contracts_by_id=contracts_by_id)

    def _base_env(self, mode: str) -> dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "XDG_CONFIG_HOME": str(self.config_home),
                "FAKE_CODEX_MODE": mode,
                "FAKE_CODEX_STEP_SLEEP": "0",
                "PYTHONPATH": str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", ""),
            }
        )
        return env

    def _run_run(
        self,
        *,
        mode: str,
        reply: str | None = None,
        dry_run: bool = False,
        json_output: bool = True,
        allow_not_loop_ready: bool = True,
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        argv = [
            sys.executable,
            "-m",
            "agent_session_loop",
            "run",
            str(self.plan_dir),
            "--cwd",
            str(self.repo_root),
            "--harness",
            "codex",
            "--state-dir",
            str(self.state_dir),
        ]
        if allow_not_loop_ready:
            argv.append("--allow-not-loop-ready")
        if json_output:
            argv.append("--json")
        if dry_run:
            argv.append("--dry-run")
        if reply is not None:
            argv.extend(["--reply", reply])
        completed = subprocess.run(
            argv,
            cwd=REPO_ROOT,
            env=self._base_env(mode),
            text=True,
            capture_output=True,
            timeout=LOOP_RUN_TIMEOUT_SECONDS,
            check=False,
        )
        payload = json.loads(completed.stdout) if json_output else {}
        return completed, payload

    def _run_questions(
        self,
        *,
        json_output: bool = True,
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | str]:
        argv = [
            sys.executable,
            "-m",
            "agent_session_loop",
            "questions",
            str(self.plan_dir),
            "--state-dir",
            str(self.state_dir),
        ]
        if json_output:
            argv.append("--json")
        completed = subprocess.run(
            argv,
            cwd=REPO_ROOT,
            env=self._base_env("reply-aware"),
            text=True,
            capture_output=True,
            timeout=LOOP_RUN_TIMEOUT_SECONDS,
            check=False,
        )
        if json_output:
            return completed, json.loads(completed.stdout)
        return completed, completed.stdout

    def _start_live_mailbox_run(self) -> subprocess.Popen[str]:
        mailbox_appenders.append_guidance(
            self.plan_dir,
            "Keep this run supervised.",
            state_dir=self.state_dir,
        )
        mailbox_leases.write_lease(
            self.plan_dir,
            "00000000-0000-0000-0000-000000000081",
            state_dir=self.state_dir,
        )
        env = self._base_env("reply-aware")
        env.update(
            {
                wait_budgets.MAILBOX_REPLY_WAIT_BASE_ENV_VAR: "3",
                wait_budgets.MAILBOX_REPLY_WAIT_UNSUPERVISED_CEILING_ENV_VAR: "5",
                wait_budgets.MAILBOX_REPLY_WAIT_POLL_ENV_VAR: "0.02",
                wait_budgets.MAILBOX_REPLY_WAIT_IO_GRACE_ENV_VAR: "0.1",
            }
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "agent_session_loop",
                "run",
                str(self.plan_dir),
                "--cwd",
                str(self.repo_root),
                "--harness",
                "codex",
                "--state-dir",
                str(self.state_dir),
                "--allow-not-loop-ready",
                "--json",
            ],
            cwd=REPO_ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        return process

    def _wait_for_runner_question(self) -> str:
        state_path = (
            state.plan_state_dir(self.plan_dir, self.state_dir) / events.STATE_FILE_NAME
        )
        deadline = time.monotonic() + QUESTION_PUBLISH_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if state_path.exists():
                try:
                    state_payload = json.loads(state_path.read_text(encoding="utf-8"))
                except OSError, json.JSONDecodeError:
                    state_payload = {}
                waiting = state_payload.get("waiting_for_reply")
                if isinstance(waiting, dict):
                    question_id = waiting.get("question_id")
                    if isinstance(question_id, str):
                        return question_id
            time.sleep(0.02)
        self.fail("runner did not publish a live mailbox question")

    def _resolve_live_question(
        self,
        question_id: str,
        *,
        action: str,
        note: str,
    ) -> dict[str, Any]:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "agent_session_loop",
                "inbox",
                "resolve",
                str(self.plan_dir),
                "--to",
                question_id,
                "--action",
                action,
                "--note",
                note,
                "--state-dir",
                str(self.state_dir),
                "--json",
            ],
            cwd=REPO_ROOT,
            env=self._base_env("reply-aware"),
            text=True,
            capture_output=True,
            timeout=LOOP_RUN_TIMEOUT_SECONDS,
            check=False,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(action, payload["message"]["action"])
        self.assertEqual(note, payload["message"]["note"])
        return payload

    def _assert_resolution_wait_cleared_promptly(
        self,
        resolution_payload: dict[str, Any],
        records: list[dict[str, Any]],
        *,
        action: str,
    ) -> None:
        cleared = [
            record
            for record in records
            if record.get("name") == events.MAILBOX_EVENT
            and isinstance(record.get("payload"), dict)
            and record["payload"].get("action") == events.MAILBOX_ACTION_WAIT_CLEARED
        ]
        self.assertEqual(1, len(cleared), records)
        cleared_payload = cleared[0]["payload"]
        message = resolution_payload["message"]
        self.assertEqual("resolution", cleared_payload["reason"])
        self.assertEqual(action, cleared_payload["resolution_action"])
        self.assertEqual(message["id"], cleared_payload["resolution_message_id"])
        self.assertEqual(message["seq"], cleared_payload["resolution_seq"])
        resolution_at = datetime.fromisoformat(message["created_at"])
        cleared_at = datetime.fromisoformat(cleared[0]["created_at"])
        reaction_seconds = (cleared_at - resolution_at).total_seconds()
        self.assertGreaterEqual(reaction_seconds, 0)
        self.assertLessEqual(reaction_seconds, 2.0)
