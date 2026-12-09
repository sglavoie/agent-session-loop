# mypy: ignore-errors
import contextlib
import io
import stat
from unittest import mock

from .asl_startup_context_support import *


class RendererPreservationCases:
    def test_a_crlf_context_file_keeps_its_line_endings(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            codex = repo_root / ".codex/AGENTS.md"
            codex.write_bytes(CODEX_DEFAULTS.replace("\n", "\r\n").encode("utf-8"))

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            raw = codex.read_bytes()
            self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"), raw)
            self.assertIsNone(
                startup_context.block_problem(
                    codex.read_text(encoding="utf-8"),
                    startup_context.render_block("codex"),
                )
            )
            self.assertEqual(
                [],
                startup_context.sync(
                    repo_root, home=repo_root, env=HARNESS_ENV, check=True
                )["stale"],
            )

    def test_unrelated_trailing_bytes_including_blank_lines_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            suffix = "\nTrailing note.\n\n\n"
            codex.write_text(
                codex.read_text(encoding="utf-8").replace(
                    "- Route: `asl supervisor-guide`",
                    "- Route: `asl nonexistent-command`",
                )
                + suffix,
                encoding="utf-8",
            )

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            block = startup_context.render_block("codex")
            self.assertEqual(
                codex.read_text(encoding="utf-8"),
                CODEX_DEFAULTS.rstrip("\n") + "\n\n" + block + "\n" + suffix,
            )

    def test_blank_only_eof_suffix_is_preserved_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            corrupted = codex.read_text(encoding="utf-8").replace(
                "- Route: `asl supervisor-guide`",
                "- Route: `asl nonexistent-command`",
            )
            codex.write_text(corrupted.rstrip("\n") + "\n\n\n", encoding="utf-8")

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            self.assertEqual(
                codex.read_text(encoding="utf-8"),
                CODEX_DEFAULTS.rstrip("\n")
                + "\n\n"
                + startup_context.render_block("codex")
                + "\n\n\n",
            )

    def test_corrupted_body_under_the_original_marker_is_restored(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            corrupted = codex.read_text(encoding="utf-8").replace(
                "- Route: `asl supervisor-guide`",
                "- Route: `asl nonexistent-command`",
            )
            codex.write_text(corrupted, encoding="utf-8")

            self.assertFalse(
                startup_context.sync(
                    repo_root, home=repo_root, env=HARNESS_ENV, check=True
                )["ok"]
            )
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            rendered = codex.read_text(encoding="utf-8")
            self.assertEqual(
                startup_context.managed_blocks(rendered),
                [startup_context.render_block("codex")],
                rendered,
            )
            self.assertNotIn("asl nonexistent-command", rendered)

    def test_copilot_receives_the_card_in_its_user_instructions(self) -> None:
        # Copilot CLI loads ~/.copilot/copilot-instructions.md in every repo.
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            rendered = (repo_root / ".copilot/copilot-instructions.md").read_text(
                encoding="utf-8"
            )
            self.assertEqual(
                [startup_context.render_block("copilot")],
                startup_context.managed_blocks(rendered),
            )

    def test_personal_claude_file_receives_only_the_card(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            personal = (repo_root / ".claude-personal/CLAUDE.md").read_text(
                encoding="utf-8"
            )
            self.assertEqual(
                personal, startup_context.render_block("claude") + "\n", personal
            )

    def test_personal_claude_file_keeps_pre_existing_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            personal = repo_root / ".claude-personal/CLAUDE.md"
            personal.write_text("# Personal\n\nAlways answer in French.\n", "utf-8")

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            rendered = personal.read_text(encoding="utf-8")
            self.assertTrue(rendered.startswith("# Personal\n"), rendered)
            self.assertIn("Always answer in French.", rendered)
            self.assertIn(startup_context.start_marker("claude"), rendered)
