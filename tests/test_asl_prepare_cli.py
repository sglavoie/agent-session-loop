"""`asl prepare` command tests."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr
from unittest import mock

from agent_session_loop import (
    authoring_paths,
    cli,
    prepare_cli,
    prepare_models,
    prepare_results,
)
from tests.support_asl_prepare_cli import PrepareCliCase


class PrepareCliTests(PrepareCliCase):
    """`asl prepare` CLI wiring and input validation."""

    def test_parser_defaults_and_handler_wiring(self) -> None:
        args = cli.build_parser().parse_args(["prepare", "plan.md"])

        self.assertIs(prepare_cli.prepare_from_args, cli.resolve_handler(args))
        self.assertEqual("plan.md", args.plan)
        self.assertFalse(args.resume)
        self.assertFalse(args.rebind_workspace)
        self.assertEqual(".", args.cwd)
        self.assertEqual("codex", args.harness)
        self.assertIsNone(args.harness_model)
        self.assertEqual("codex", args.validator_harness)
        self.assertIsNone(args.validator_model)
        self.assertIsNone(args.validator_effort)
        self.assertEqual(prepare_models.DEFAULT_VALIDATOR_JOBS, args.validator_jobs)
        self.assertEqual(
            prepare_models.DEFAULT_VALIDATOR_TIMEOUT_SECONDS, args.validator_timeout
        )
        self.assertEqual(
            prepare_models.DEFAULT_VALIDATOR_HEARTBEAT_SECONDS,
            args.validator_heartbeat,
        )
        self.assertIsNone(args.review_harness)
        self.assertIsNone(args.review_harness_model)
        self.assertIsNone(args.base_dir)
        self.assertIsNone(args.state_dir)
        self.assertTrue(args.unsafe_bypass)
        self.assertFalse(args.json)

    def test_review_harness_equal_to_harness_is_input_error(self) -> None:
        source = self._write_source()
        code, stdout, _stderr = self._run_cli(
            str(source),
            "--cwd",
            str(self.repo),
            "--harness",
            "codex",
            "--review-harness",
            "codex",
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual("prepare", payload["command"])
        self.assertEqual("input-error", payload["reason"])
        self.assertIn("must differ", payload["error"])

    def test_non_utf8_source_plan_is_input_error(self) -> None:
        source = self.tmp_path / "bad-plan.md"
        source.write_bytes(b"# P\n\n## Session 1: a\n\n\xff\n")

        code, stdout, _stderr = self._run_cli(
            str(source), "--cwd", str(self.repo), "--json"
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("input-error", payload["reason"])
        self.assertIn("can't decode byte", payload["error"])

    def test_rebind_workspace_requires_resume(self) -> None:
        source = self._write_source()
        code, stdout, _stderr = self._run_cli(
            str(source),
            "--cwd",
            str(self.repo),
            "--rebind-workspace",
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("input-error", payload["reason"])
        self.assertTrue(payload["rebind_workspace"])
        self.assertIn("requires --resume", payload["error"])

    def test_rebind_concurrency_error_has_distinct_reason_and_context(self) -> None:
        plan_dir = self.tmp_path / "plan"
        plan_dir.mkdir()
        (plan_dir / "manifest.md").write_text("# Plan\n", encoding="utf-8")
        (plan_dir / "context.md").write_text("# Context\n", encoding="utf-8")
        rebind_error = prepare_results._WorkspaceRebindConcurrencyError(
            "cannot lock plan for workspace rebind: busy",
            old_workspace={"workspace_root": "/old"},
            new_workspace={"workspace_root": "/new"},
            stage=prepare_results.PREPARE_STAGE_WORKSPACE,
        )

        with mock.patch.object(prepare_cli, "prepare_plan", side_effect=rebind_error):
            code, stdout, _stderr = self._run_cli(
                str(plan_dir),
                "--resume",
                "--rebind-workspace",
                "--cwd",
                str(self.repo),
                "--json",
            )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("workspace-rebind-failed", payload["reason"])
        self.assertTrue(payload["rebind_workspace"])
        self.assertEqual(
            prepare_results.PREPARE_STAGE_WORKSPACE,
            payload["workspace_rebind"]["failure_stage"],
        )
        self.assertEqual("/old", payload["workspace_rebind"]["old"]["workspace_root"])
        self.assertEqual("/new", payload["workspace_rebind"]["new"]["workspace_root"])

    def test_run_parser_rejects_rebind_workspace(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            cli.build_parser().parse_args(["run", "/tmp/plan", "--rebind-workspace"])
        self.assertEqual(2, raised.exception.code)
        self.assertIn("unrecognized arguments", stderr.getvalue())

    def test_review_harness_model_requires_review_harness(self) -> None:
        source = self._write_source()
        code, stdout, _stderr = self._run_cli(
            str(source),
            "--cwd",
            str(self.repo),
            "--review-harness-model",
            "claude-opus-4",
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("input-error", payload["reason"])
        self.assertEqual("claude-opus-4", payload["review_harness_model"])
        self.assertIn("requires --review-harness", payload["error"])

    def test_validator_numeric_controls_must_be_positive(self) -> None:
        source = self._write_source()
        for flag in (
            "--validator-jobs",
            "--validator-timeout",
            "--validator-heartbeat",
        ):
            with self.subTest(flag=flag):
                code, stdout, _stderr = self._run_cli(
                    str(source),
                    "--cwd",
                    str(self.repo),
                    flag,
                    "0",
                    "--json",
                )

                self.assertEqual(1, code)
                payload = json.loads(stdout)
                self.assertEqual("input-error", payload["reason"])
                self.assertIn("must be a positive integer", payload["error"])

    def test_missing_source_file_is_input_error(self) -> None:
        code, stdout, _stderr = self._run_cli(
            str(self.tmp_path / "missing.md"),
            "--cwd",
            str(self.repo),
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("input-error", payload["reason"])
        self.assertIn("source plan file does not exist", payload["error"])

    def test_split_plan_directory_source_hints_resume(self) -> None:
        plan_dir = self.tmp_path / "split-plan"
        plan_dir.mkdir()
        (plan_dir / "manifest.md").write_text("# Manifest\n", encoding="utf-8")
        (plan_dir / "context.md").write_text("# Context\n", encoding="utf-8")
        code, stdout, _stderr = self._run_cli(
            str(plan_dir), "--cwd", str(self.repo), "--json"
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("input-error", payload["reason"])
        self.assertIn("is a directory, not a file", payload["error"])
        self.assertIn("pass --resume", payload["error"])

    def test_plain_directory_source_does_not_hint_resume(self) -> None:
        code, stdout, _stderr = self._run_cli(
            str(self.tmp_path), "--cwd", str(self.repo), "--json"
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertIn("is a directory, not a file", payload["error"])
        self.assertNotIn("--resume", payload["error"])

    def test_missing_cwd_is_cwd_error(self) -> None:
        source = self._write_source()
        code, stdout, _stderr = self._run_cli(
            str(source),
            "--cwd",
            str(self.tmp_path / "no-such-repo"),
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("cwd-error", payload["reason"])

    def test_resume_requires_existing_plan_directory(self) -> None:
        empty_dir = self.tmp_path / "not-a-plan"
        empty_dir.mkdir()
        code, stdout, _stderr = self._run_cli(
            str(empty_dir),
            "--resume",
            "--cwd",
            str(self.repo),
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("input-error", payload["reason"])
        self.assertIn("manifest.md", payload["error"])

    def test_already_split_source_reports_already_split_with_its_outputs(
        self,
    ) -> None:
        # A duplicate split used to fall through the generic PlanError branch
        # as plan-structure, which reads as "the plan directory is malformed".
        source = self._write_source()
        existing = f"{self.base_dir / 'abc-def'} [draft]"
        with mock.patch.object(
            prepare_cli,
            "prepare_plan",
            side_effect=authoring_paths.DuplicateSplitError("abc-def", (existing,)),
        ):
            code, stdout, _stderr = self._run_cli(
                str(source),
                "--cwd",
                str(self.repo),
                "--base-dir",
                str(self.base_dir),
                "--json",
            )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("already-split", payload["reason"])
        self.assertEqual(
            {"plan_id": "abc-def", "existing_outputs": [existing]},
            payload["details"],
        )
        self.assertIn("--resume", payload["error"])
        self.assertIn("--force-new", payload["error"])

    def test_single_session_source_returns_needs_plan_iteration(self) -> None:
        source = self._write_source(session_count=1)
        code, stdout, _stderr = self._run_cli(
            str(source),
            "--cwd",
            str(self.repo),
            "--base-dir",
            str(self.base_dir),
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("needs-plan-iteration", payload["reason"])
        self.assertIsNone(payload["plan_dir"])
        message = payload["blockers"][0]["message"]
        self.assertIn("supported H2-H6", message)
        self.assertIn("'Session <id>' headings", message)
        self.assertNotIn("'## Session <id>'", message)
        # The structure gate fails before any output directory is created.
        self.assertFalse(self.base_dir.exists())

    def test_malformed_session_heading_fails_structure_gate_atomically(self) -> None:
        malformed = "#### Session 02 / Broken"
        source = self._write_source(heading_by_id={"2": malformed})
        source_lines = source.read_text(encoding="utf-8").splitlines()
        line_number = source_lines.index(malformed) + 1

        code, stdout, _stderr = self._run_cli(
            str(source),
            "--cwd",
            str(self.repo),
            "--base-dir",
            str(self.base_dir),
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("needs-plan-iteration", payload["reason"])
        self.assertIsNone(payload["plan_dir"])
        self.assertEqual(1, len(payload["blockers"]))
        blocker = payload["blockers"][0]
        self.assertEqual("structure", blocker["stage"])
        self.assertIn(f"line {line_number}", blocker["message"])
        self.assertIn("unsupported title separator", blocker["message"])
        self.assertIn(malformed, blocker["message"])
        self.assertFalse(self.base_dir.exists())

    def test_missing_contract_returns_needs_plan_iteration(self) -> None:
        source = self._write_source(omit_contract_for=("2",))
        code, stdout, _stderr = self._run_cli(
            str(source),
            "--cwd",
            str(self.repo),
            "--base-dir",
            str(self.base_dir),
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(stdout)
        self.assertEqual("needs-plan-iteration", payload["reason"])
        blockers = payload["blockers"]
        self.assertEqual(1, len(blockers))
        self.assertEqual("2", blockers[0]["session_id"])
        self.assertIn("Completion Contract", blockers[0]["message"])
        self.assertFalse(self.base_dir.exists())
