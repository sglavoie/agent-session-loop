"""Shared plan fixtures and CLI runners for the progress CLI tests."""

from __future__ import annotations

# ruff: noqa: F403, F405
from tests.asl_progress_test_support import *


class ProgressCliBase(unittest.TestCase):
    """Fixtures for ``asl backfill-progress`` and ``asl progress``."""

    def _write_completed_plan(
        self,
        plan_dir: Path,
        session_ids: tuple[str, ...] = ("1", "2", "3"),
    ) -> None:
        plan_dir.mkdir(parents=True, exist_ok=True)
        (plan_dir / "context.md").write_text("# Context\n", encoding="utf-8")
        (plan_dir / "manifest.md").write_text("# Manifest\n", encoding="utf-8")
        for session_id in session_ids:
            filename = plans_session_ids.session_id_to_filename(session_id)
            label = plans_session_ids.session_id_display_label(session_id)
            (plan_dir / filename).write_text(
                "\n".join(
                    [
                        f"# {label}: Test",
                        "",
                        "Instructions.",
                        "",
                        "## Handoff",
                        "",
                        "- **Status**: complete",
                        f"- **Files modified**: file-{session_id}.py",
                        f"- **Key decisions**: decision for {session_id}",
                        "- **Blockers for next session**: (none)",
                        f"- **Notes**: notes for {session_id}",
                        "",
                        "### Discovered Facts",
                        "",
                        f"- fact about {session_id}",
                        "",
                        "### Open Questions",
                        "",
                        f"- question about {session_id}",
                        "",
                    ]
                ),
                encoding="utf-8",
            )

    def _run_backfill(
        self,
        plan_dir: Path,
        *,
        force: bool = False,
        dry_run: bool = False,
        as_json: bool = False,
    ) -> tuple[int, str, str]:
        args = argparse.Namespace(
            plan_dir=str(plan_dir),
            force=force,
            dry_run=dry_run,
            json=as_json,
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = progress_cli.backfill_progress_from_args(args)
        return code, out.getvalue(), err.getvalue()

    def _run_progress(
        self,
        plan_dir: Path,
        *,
        tail: bool = False,
        json_output: bool = False,
    ) -> tuple[int, str, str]:
        args = argparse.Namespace(
            plan_dir=str(plan_dir),
            tail=tail,
            json=json_output,
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = progress_cli.progress_from_args(args)
        return code, out.getvalue(), err.getvalue()
