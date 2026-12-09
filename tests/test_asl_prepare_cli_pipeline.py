"""`asl prepare` pipeline output tests."""

from __future__ import annotations

import json
import shlex
import time
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    harnesses,
    plans_files,
    prepare,
    prepare_models,
)
from tests.support import (
    _prepare_pipeline_payload,
)
from tests.support_asl_prepare_cli import PrepareCliCase


class PrepareCliPipelineTests(PrepareCliCase):
    """`asl prepare` validator harness runs and their output."""

    def test_prepare_success_via_default_validator_harness(self) -> None:
        source = self._write_source()
        canonical_repo = plans_files.canonicalize_path(self.repo)
        payload = _prepare_pipeline_payload(str(canonical_repo), ("1", "2"))

        def fake_run_harness(name: str, **kwargs: object) -> harnesses.HarnessResult:
            self.assertEqual("claude", name)
            self.assertTrue(
                str(kwargs["prompt"]).startswith(
                    prepare_models.VALIDATION_PACKET_HEADING_PREFIX
                )
            )
            self.assertEqual("claude-opus-validator", kwargs["model"])
            self.assertEqual("high", kwargs["effort"])
            self.assertEqual(17, kwargs["timeout"])
            self.assertFalse(kwargs["unsafe_bypass"])
            self.assertIsNone(kwargs["plan_dir"])
            access = kwargs["access"]
            assert isinstance(access, harnesses.AccessProfile)
            self.assertEqual("audit-read-only", access.name)
            return harnesses.HarnessResult(
                argv=["claude"],
                returncode=0,
                stdout="",
                stderr="",
                last_message=json.dumps(payload),
                name="claude",
            )

        with mock.patch.object(
            harnesses, "run_harness", side_effect=fake_run_harness
        ) as run_mock:
            code, stdout, stderr = self._run_cli(
                str(source),
                "--cwd",
                str(self.repo),
                "--harness",
                "codex",
                "--harness-model",
                "gpt-5",
                "--validator-harness",
                "claude",
                "--validator-model",
                "claude-opus-validator",
                "--validator-effort",
                "high",
                "--validator-jobs",
                "3",
                "--validator-timeout",
                "17",
                "--validator-heartbeat",
                "4",
                "--review-harness",
                "claude",
                "--review-harness-model",
                "claude-opus-4",
                "--base-dir",
                str(self.base_dir),
                "--state-dir",
                str(self.state_dir),
                "--json",
            )

        self.assertEqual(0, code, stderr)
        response = json.loads(stdout)
        self.assertTrue(response["ok"])
        self.assertEqual("ok", response["reason"])
        self.assertEqual("gpt-5", response["harness_model"])
        self.assertEqual("claude-opus-validator", response["validator_model"])
        self.assertEqual("high", response["validator_effort"])
        self.assertEqual(3, response["validator_jobs"])
        self.assertEqual(17, response["validator_timeout"])
        self.assertEqual(4, response["validator_heartbeat"])
        self.assertEqual("claude", response["validator"]["harness"])
        self.assertEqual("claude-opus-4", response["review_harness_model"])
        self.assertTrue(response["marked_loop_ready"])
        self.assertEqual(1, run_mock.call_count)
        plan_dir = Path(response["plan_dir"])
        self.assertTrue((plan_dir / "session-1.md").is_file())
        self.assertTrue((plan_dir / "session-1.expand.md").is_file())
        manifest = (plan_dir / "manifest.md").read_text(encoding="utf-8")
        self.assertIn("**Readiness**: loop-ready", manifest)
        self.assertEqual(
            shlex.join(
                [
                    "asl",
                    "run",
                    str(plan_dir),
                    "--cwd",
                    str(canonical_repo),
                    "--harness",
                    "codex",
                    "--harness-model",
                    "gpt-5",
                    "--review-harness",
                    "claude",
                    "--review-harness-model",
                    "claude-opus-4",
                ]
            ),
            response["run_command"],
        )
        self.assertIn("--harness-model gpt-5", response["resume_command"])
        self.assertIn(
            "--validator-model claude-opus-validator", response["resume_command"]
        )
        self.assertIn("--validator-effort high", response["resume_command"])
        self.assertIn("--validator-jobs 3", response["resume_command"])
        self.assertIn("--validator-timeout 17", response["resume_command"])
        self.assertIn("--validator-heartbeat 4", response["resume_command"])
        self.assertIn(
            "--review-harness-model claude-opus-4",
            response["resume_command"],
        )

    def test_omitted_validator_selection_uses_harness_native_defaults(self) -> None:
        source = self._write_source()
        canonical_repo = plans_files.canonicalize_path(self.repo)
        payload = _prepare_pipeline_payload(str(canonical_repo), ("1", "2"))

        def fake_run_harness(name: str, **kwargs: object) -> harnesses.HarnessResult:
            self.assertEqual("codex", name)
            self.assertIsNone(kwargs["model"])
            self.assertIsNone(kwargs["effort"])
            self.assertEqual(
                prepare_models.DEFAULT_VALIDATOR_TIMEOUT_SECONDS, kwargs["timeout"]
            )
            return harnesses.HarnessResult(
                argv=["codex"],
                returncode=0,
                stdout="",
                stderr="",
                last_message=json.dumps(payload),
                name="codex",
            )

        with mock.patch.object(harnesses, "run_harness", side_effect=fake_run_harness):
            code, stdout, stderr = self._run_cli(
                str(source),
                "--cwd",
                str(self.repo),
                "--base-dir",
                str(self.base_dir),
                "--state-dir",
                str(self.state_dir),
                "--json",
            )

        self.assertEqual(0, code, stderr)
        response = json.loads(stdout)
        self.assertIsNone(response["validator_model"])
        self.assertIsNone(response["validator_effort"])

    def test_validator_heartbeat_keeps_json_stdout_clean(self) -> None:
        source = self._write_source()
        canonical_repo = plans_files.canonicalize_path(self.repo)
        payload = _prepare_pipeline_payload(str(canonical_repo), ("1", "2"))

        def slow_launch(*_args: object, **_kwargs: object) -> object:
            time.sleep(1.1)
            return payload

        with mock.patch.object(prepare, "_launch_validator", side_effect=slow_launch):
            code, stdout, stderr = self._run_cli(
                str(source),
                "--cwd",
                str(self.repo),
                "--base-dir",
                str(self.base_dir),
                "--state-dir",
                str(self.state_dir),
                "--validator-heartbeat",
                "1",
                "--json",
            )

        self.assertEqual(0, code, stderr)
        self.assertTrue(json.loads(stdout)["ok"])
        self.assertIn("validator heartbeat", stderr)

    def test_text_output_reports_resume_command_on_validator_failure(self) -> None:
        source = self._write_source()

        def failing_run_harness(name: str, **kwargs: object) -> harnesses.HarnessResult:
            return harnesses.HarnessResult(
                argv=["codex"],
                returncode=1,
                stdout="",
                stderr="usage limit reached",
                name="codex",
            )

        with mock.patch.object(
            harnesses, "run_harness", side_effect=failing_run_harness
        ):
            code, stdout, stderr = self._run_cli(
                str(source),
                "--cwd",
                str(self.repo),
                "--harness-model",
                "gpt-5",
                "--review-harness",
                "claude",
                "--review-harness-model",
                "claude-opus-4",
                "--base-dir",
                str(self.base_dir),
                "--state-dir",
                str(self.state_dir),
            )

        self.assertEqual(1, code)
        self.assertIn("Resume with: asl prepare --resume", stdout)
        self.assertIn("--harness-model gpt-5", stdout)
        self.assertIn("--review-harness claude", stdout)
        self.assertIn("--review-harness-model claude-opus-4", stdout)
        self.assertIn("asl prepare:", stderr)
        # The failed preparation directory is preserved as draft.
        plan_dirs = list(self.base_dir.iterdir())
        self.assertEqual(1, len(plan_dirs))
        manifest = (plan_dirs[0] / "manifest.md").read_text(encoding="utf-8")
        self.assertIn("**Readiness**: draft", manifest)
