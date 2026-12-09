# mypy: ignore-errors
import contextlib
import io
import stat
from unittest import mock

from .asl_startup_context_support import *


class RendererSyncCases:
    def test_sync_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)

            first = startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            snapshot = {
                record["path"]: (repo_root / record["path"]).read_bytes()
                for record in first["files"]
            }
            second = startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            self.assertEqual(second["written"], [])
            for path, content in snapshot.items():
                self.assertEqual((repo_root / path).read_bytes(), content, path)

    def test_sync_replaces_context_files_atomically_keeping_mode_and_links(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            codex = repo_root / ".codex/AGENTS.md"
            codex.chmod(0o600)
            dotfiles = Path(temp_dir) / "dotfiles/CLAUDE.md"
            dotfiles.parent.mkdir()
            claude = repo_root / ".claude/CLAUDE.md"
            claude.rename(dotfiles)
            claude.symlink_to(dotfiles)
            replaced: list[Path] = []
            original = startup_context.durability.replace_text

            def recording(path: Path, text: str, **kwargs: Any) -> None:
                replaced.append(path)
                original(path, text, **kwargs)

            with mock.patch.object(
                startup_context.durability, "replace_text", recording
            ):
                startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            self.assertIn(codex, replaced)
            self.assertIn(dotfiles.resolve(), replaced)
            self.assertEqual(stat.S_IMODE(codex.stat().st_mode), 0o600)
            self.assertTrue(claude.is_symlink(), "the context link must survive")
            self.assertIn(
                startup_context.start_marker("claude"),
                dotfiles.read_text(encoding="utf-8"),
            )

    def test_sync_preserves_unrelated_startup_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            codex = (repo_root / ".codex/AGENTS.md").read_text(encoding="utf-8")
            claude = (repo_root / ".claude/CLAUDE.md").read_text(encoding="utf-8")
            self.assertTrue(codex.startswith(CODEX_DEFAULTS.rstrip("\n")), codex)
            self.assertTrue(claude.startswith(CLAUDE_DEFAULTS.rstrip("\n")), claude)
            self.assertIn("<!-- CODEGRAPH_END -->", codex)
            self.assertIn("<!-- CODEGRAPH_END -->", claude)
            self.assertIn("`sed` here is GNU `sed`.", claude)

    def test_rerendering_replaces_the_block_without_appending_a_second_one(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            stale = codex.read_text(encoding="utf-8").replace(
                "- status: `asl status PLAN_DIR --json`",
                "- status: `asl status PLAN_DIR`",
            )
            codex.write_text(stale, encoding="utf-8")

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            rendered = codex.read_text(encoding="utf-8")
            self.assertEqual(rendered.count(startup_context.END_MARKER), 1)
            self.assertIn(startup_context.start_marker("codex"), rendered)
            self.assertTrue(rendered.startswith(CODEX_DEFAULTS.rstrip("\n")), rendered)

    def test_malformed_start_marker_is_replaced_not_duplicated(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            codex.write_text(
                codex.read_text(encoding="utf-8").replace(
                    startup_context.start_marker("codex"),
                    f"{startup_context.START_MARKER_PREFIX} not-a-digest -->",
                ),
                encoding="utf-8",
            )

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            rendered = codex.read_text(encoding="utf-8")
            self.assertEqual(
                startup_context.managed_blocks(rendered),
                [startup_context.render_block("codex")],
                rendered,
            )
            self.assertTrue(rendered.startswith(CODEX_DEFAULTS.rstrip("\n")), rendered)
            self.assertIn("<!-- CODEGRAPH_END -->", rendered)

    def test_duplicate_blocks_collapse_into_one(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            block = startup_context.render_block("codex")
            codex.write_text(
                codex.read_text(encoding="utf-8")
                + "\nTrailing note.\n\n"
                + block
                + "\n",
                encoding="utf-8",
            )

            payload = startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            self.assertIn(".codex/AGENTS.md", payload["written"])
            rendered = codex.read_text(encoding="utf-8")
            self.assertEqual(
                startup_context.managed_blocks(rendered), [block], rendered
            )
            self.assertIn("Trailing note.", rendered)
            self.assertTrue(rendered.startswith(CODEX_DEFAULTS.rstrip("\n")), rendered)

    def test_orphaned_start_marker_replaces_the_stale_card_body(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            orphaned = (
                codex.read_text(encoding="utf-8")
                .replace(f"\n{startup_context.END_MARKER}", "")
                .replace(
                    "- status: `asl status PLAN_DIR --json`",
                    "- status: `asl status PLAN_DIR`",
                )
            )
            codex.write_text(orphaned + "\n## My Notes\n\nKeep me.\n", encoding="utf-8")

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            rendered = codex.read_text(encoding="utf-8")
            self.assertEqual(
                startup_context.managed_blocks(rendered),
                [startup_context.render_block("codex")],
                rendered,
            )
            self.assertNotIn("- status: `asl status PLAN_DIR`\n", rendered)
            self.assertEqual(rendered.count(startup_context.CARD_HEADING), 1, rendered)
            self.assertTrue(rendered.startswith(CODEX_DEFAULTS.rstrip("\n")), rendered)
            self.assertIn("<!-- CODEGRAPH_END -->", rendered)
            self.assertTrue(rendered.endswith("## My Notes\n\nKeep me.\n"), rendered)

    def test_orphaned_start_marker_with_corrupted_heading_is_repaired(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            orphaned = (
                codex.read_text(encoding="utf-8")
                .replace(f"\n{startup_context.END_MARKER}", "")
                .replace(startup_context.CARD_HEADING, "## ASL Supervison")
                .replace(
                    "- status: `asl status PLAN_DIR --json`",
                    "- status: `asl obsolete-command`",
                )
            )
            codex.write_text(orphaned + "\n## My Notes\n\nKeep me.\n", encoding="utf-8")

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            rendered = codex.read_text(encoding="utf-8")
            self.assertEqual(
                startup_context.managed_blocks(rendered),
                [startup_context.render_block("codex")],
                rendered,
            )
            self.assertNotIn("ASL Supervison", rendered)
            self.assertNotIn("asl obsolete-command", rendered)
            self.assertTrue(rendered.endswith("## My Notes\n\nKeep me.\n"), rendered)

    def test_orphaned_start_marker_with_missing_heading_is_repaired(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            orphaned = (
                codex.read_text(encoding="utf-8")
                .replace(f"\n{startup_context.END_MARKER}", "")
                .replace(startup_context.CARD_HEADING + "\n", "")
                .replace(
                    "- status: `asl status PLAN_DIR --json`",
                    "- status: `asl obsolete-command`",
                )
            )
            codex.write_text(orphaned + "\n## My Notes\n\nKeep me.\n", encoding="utf-8")

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            rendered = codex.read_text(encoding="utf-8")
            self.assertEqual(
                startup_context.managed_blocks(rendered),
                [startup_context.render_block("codex")],
                rendered,
            )
            self.assertNotIn("asl obsolete-command", rendered)
            self.assertTrue(rendered.endswith("## My Notes\n\nKeep me.\n"), rendered)

    def test_orphaned_start_marker_keeps_prose_written_directly_after_the_card(
        self,
    ) -> None:
        # No heading separates the operator's own rule from the card, so the
        # next boundary is not where the card ends: its last card line is.
        with tempfile.TemporaryDirectory() as temp_dir:
            repo_root = self.build_repo(temp_dir)
            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)
            codex = repo_root / ".codex/AGENTS.md"
            orphaned = codex.read_text(encoding="utf-8").replace(
                f"\n{startup_context.END_MARKER}", ""
            )
            codex.write_text(
                orphaned + "\nMy own rule: never push.\n", encoding="utf-8"
            )

            startup_context.sync(repo_root, home=repo_root, env=HARNESS_ENV)

            rendered = codex.read_text(encoding="utf-8")
            self.assertEqual(
                startup_context.managed_blocks(rendered),
                [startup_context.render_block("codex")],
                rendered,
            )
            self.assertTrue(
                rendered.endswith("\n\nMy own rule: never push.\n"), rendered
            )
