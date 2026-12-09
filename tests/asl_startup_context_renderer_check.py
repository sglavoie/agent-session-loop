# mypy: ignore-errors
import contextlib
import io
import stat
from unittest import mock

from .asl_startup_context_support import *


class RendererCheckCases:
    def test_check_reports_stale_output_without_rewriting_it(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            stale = codex.read_text(encoding="utf-8").replace(
                "## ASL Supervision", "## Outdated Heading"
            )
            codex.write_text(stale, encoding="utf-8")

            payload = startup_context.sync(
                repo_root, home=repo_root, env=HARNESS_ENV, check=True
            )

            self.assertFalse(payload["ok"])
            self.assertEqual(payload["stale"], [".codex/AGENTS.md"])
            self.assertEqual(payload["written"], [])
            self.assertEqual(codex.read_text(encoding="utf-8"), stale)

    def test_check_reports_a_missing_context_file_as_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            copilot = repo_root / ".copilot/copilot-instructions.md"
            copilot.unlink()
            codex = repo_root / ".codex/AGENTS.md"
            codex.write_text(
                codex.read_text(encoding="utf-8").replace(
                    "## ASL Supervision", "## Outdated Heading"
                ),
                encoding="utf-8",
            )

            payload = startup_context.sync(
                repo_root, home=repo_root, env=HARNESS_ENV, check=True
            )
            stdout = io.StringIO()
            with (
                mock.patch.object(
                    startup_context.install_verify_common.os,
                    "environ",
                    HARNESS_ENV,
                ),
                contextlib.redirect_stdout(stdout),
            ):
                code = startup_context.main(
                    ["--check", "--repo-root", str(repo_root), "--home", str(repo_root)]
                )

            self.assertFalse(payload["ok"])
            self.assertEqual(payload["missing"], [".copilot/copilot-instructions.md"])
            self.assertIn(".copilot/copilot-instructions.md", payload["stale"])
            self.assertEqual(payload["remedy"], "just sync-skills")
            self.assertFalse(copilot.exists(), "--check never creates a file")
            self.assertEqual(code, 1)
            output = stdout.getvalue()
            self.assertIn("missing: .copilot/copilot-instructions.md", output)
            self.assertNotIn("stale: .copilot/copilot-instructions.md", output)
            self.assertIn("stale: .codex/AGENTS.md", output)
            self.assertIn("just sync-skills", output)

    def test_a_context_file_that_is_not_utf8_is_reported_and_left_alone(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            claude = repo_root / ".claude/CLAUDE.md"
            latin1 = b"# Notes\ncaf\xe9\n"
            claude.write_bytes(latin1)

            for check in (True, False):
                with self.subTest(check=check):
                    stdout = io.StringIO()
                    with (
                        mock.patch.object(
                            startup_context.install_verify_common.os,
                            "environ",
                            HARNESS_ENV,
                        ),
                        contextlib.redirect_stdout(stdout),
                    ):
                        code = startup_context.main(
                            [
                                *(["--check"] if check else []),
                                "--repo-root",
                                str(repo_root),
                                "--home",
                                str(repo_root),
                            ]
                        )
                    payload = startup_context.sync(
                        repo_root, home=repo_root, env=HARNESS_ENV, check=True
                    )

                    self.assertEqual(code, 1)
                    self.assertFalse(payload["ok"])
                    self.assertEqual(payload["unreadable"], [".claude/CLAUDE.md"])
                    self.assertNotIn(".claude/CLAUDE.md", payload["stale"])
                    self.assertEqual(claude.read_bytes(), latin1)
                    output = stdout.getvalue()
                    self.assertIn("unreadable: .claude/CLAUDE.md", output)
                    self.assertNotIn("up to date", output)

    def test_checked_in_generated_blocks_are_current(self) -> None:
        payload = startup_context.sync(REPO_ROOT, check=True, reference_only=True)

        self.assertTrue(payload["ok"], payload["stale"])

    def test_card_stays_under_the_always_loaded_line_ceiling(self) -> None:
        for harness in startup_context.CONTEXT_HARNESSES:
            block = startup_context.render_block(harness)
            self.assertLessEqual(len(block.splitlines()), 20, harness)

    def test_absent_harness_roots_are_skipped_and_never_created(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            home = Path(temp_dir) / "home"
            (home / ".codex").mkdir(parents=True)

            payload = startup_context.sync(REPO_ROOT, home=home, check=True, env={})
            written = startup_context.sync(REPO_ROOT, home=home, env={})

            self.assertEqual(
                [record["path"] for record in payload["files"]][:1],
                [".codex/AGENTS.md"],
            )
            self.assertIn(".codex/AGENTS.md", written["written"])
            self.assertFalse((home / ".claude").exists())
            self.assertFalse((home / ".claude-personal").exists())
            self.assertEqual(
                [root["path"] for root in payload["harness_roots"]["found"]],
                [".codex"],
            )
            self.assertIn(
                {"path": "~/.claude", "reason": "not present"},
                payload["harness_roots"]["skipped"],
            )

    def test_extra_claude_roots_come_from_the_environment(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            home = Path(temp_dir) / "home"
            (home / ".claude-work").mkdir(parents=True)

            startup_context.sync(
                REPO_ROOT,
                home=home,
                env={"CLAUDE_CONFIG_DIR": str(home / ".claude-work")},
            )

            self.assertEqual(
                (home / ".claude-work/CLAUDE.md").read_text(encoding="utf-8"),
                startup_context.render_block("claude") + "\n",
            )

    def test_card_commands_come_from_the_supervisor_guide(self) -> None:
        block = startup_context.render_block("claude")

        self.assertIn("`asl supervisor-guide`", block)
        self.assertIn(
            "asl outbox supervise PLAN_DIR --supervision-id SUPERVISION_ID", block
        )
        self.assertIn("/asl asl run PLAN_DIR", block)
        self.assertNotIn("$asl", block)

    def test_card_routes_unlisted_questions_to_the_guide(self) -> None:
        block = startup_context.render_block("claude")

        self.assertIn("Run the route command for anything not listed", block)
        self.assertIn("detached helper launch", block)
        self.assertIn("`asl inbox resolve`", block)
        self.assertIn("leaf `--help`", block)
