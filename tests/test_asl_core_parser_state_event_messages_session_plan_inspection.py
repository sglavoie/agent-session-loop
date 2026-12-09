"""Event message formatting, session ids, and plan inspection.

Split from tests/test_asl_core.py."""

from __future__ import annotations

import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from agent_session_loop import (
    plans_errors,
    plans_files,
    plans_session_ids,
    plans_snapshot,
    state_status,
    state_status_text,
)
from tests.asl_core_support import ParserAndStateTestsBase
from tests.support import (
    write_plan,
)


class ParserAndStateSessionPlanTests(ParserAndStateTestsBase):
    def test_session_id_helpers_parse_sort_and_reject_invalid_ids(self) -> None:
        parsed = [
            plans_session_ids.parse_session_id(value)
            for value in ("2.10", "2", "10", "2.1", "2.2")
        ]

        self.assertEqual(
            ["2", "2.1", "2.2", "2.10", "10"],
            [
                session_id.value
                for session_id in sorted(parsed, key=lambda item: item.sort_key)
            ],
        )
        self.assertEqual((2, 1), plans_session_ids.parse_session_id("2.1").components)
        self.assertEqual(
            "session-2.1.md", plans_session_ids.session_id_to_filename("2.1")
        )
        self.assertEqual(
            "session-2.1.expand.md",
            plans_session_ids.session_id_to_expansion_filename("2.1"),
        )
        self.assertEqual(
            "Session 2.1", plans_session_ids.session_id_display_label("2.1")
        )

        for value in ("0", "01", "1.0", "1.", "1..2", "1.a", "a"):
            with self.subTest(value=value):
                self.assertFalse(plans_session_ids.is_valid_session_id(value))
                with self.assertRaises(ValueError):
                    plans_session_ids.parse_session_id(value)

    def test_session_filename_helpers_match_dotted_files_exactly(self) -> None:
        session_id = plans_session_ids.session_id_from_filename("session-2.1.md")
        expansion_id = plans_session_ids.session_id_from_expansion_filename(
            "session-2.1.expand.md"
        )

        self.assertIsNotNone(session_id)
        self.assertIsNotNone(expansion_id)
        self.assertEqual("2.1", session_id.value)
        self.assertEqual("2.1", expansion_id.value)

        self.assertIsNone(
            plans_session_ids.session_id_from_filename("session-2.1.expand.md")
        )
        self.assertIsNone(plans_session_ids.session_id_from_filename("session-02.md"))
        self.assertIsNone(
            plans_session_ids.session_id_from_expansion_filename("session-2.1.md")
        )
        self.assertIsNone(
            plans_session_ids.session_id_from_expansion_filename(
                "session-2.01.expand.md"
            )
        )

    def test_inspect_plan_reports_noncanonical_leading_zero_session_files(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            plan_dir.mkdir(parents=True)
            (plan_dir / "context.md").write_text("# Context\n", encoding="utf-8")
            (plan_dir / "manifest.md").write_text("# Manifest\n", encoding="utf-8")
            (plan_dir / "session-01.md").write_text(
                "# Session 01\n\n## Handoff\n\n- **Status**: pending\n",
                encoding="utf-8",
            )
            (plan_dir / "session-2.01.md").write_text(
                "# Session 2.01\n\n## Handoff\n\n- **Status**: pending\n",
                encoding="utf-8",
            )
            (plan_dir / "session-01.expand.md").write_text(
                "ignored for session discovery\n", encoding="utf-8"
            )

            with self.assertRaises(plans_errors.PlanError) as raised:
                plans_snapshot.inspect_plan(plan_dir)

            message = str(raised.exception)
            self.assertIn("no canonical session-<id>.md files found", message)
            self.assertIn("leading zeroes are invalid", message)
            self.assertIn("session-01.md -> session-1.md", message)
            self.assertIn("session-2.01.md -> session-2.1.md", message)

    def test_inspect_plan_sorts_exact_session_files_and_finds_next_pending(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("complete", "pending", "complete"))
            (plan_dir / "session-10.expand.md").write_text(
                "ignored\n", encoding="utf-8"
            )
            (plan_dir / "session-10.md").write_text(
                "# Session 10\n\n## Handoff\n\n- **Status**: pending\n",
                encoding="utf-8",
            )

            snapshot = plans_snapshot.inspect_plan(plan_dir)

            self.assertEqual(
                [1, 2, 3, 10], [session.number for session in snapshot.sessions]
            )
            self.assertEqual(
                ["complete", "pending", "complete", "pending"],
                [session.status for session in snapshot.sessions],
            )
            self.assertEqual(2, snapshot.next_pending.number)
            self.assertEqual(plans_files.path_sha256(plan_dir), snapshot.path_hash)

    def test_inspect_plan_uses_manifest_title_for_status_projection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            state_dir = Path(tmp) / "state"
            write_plan(plan_dir, ("pending",))
            (plan_dir / "context.md").write_text("# Context decoy\n", encoding="utf-8")
            (plan_dir / "manifest.md").write_text(
                "# Durable plan title\n", encoding="utf-8"
            )

            snapshot = plans_snapshot.inspect_plan(plan_dir)
            payload = state_status.status_payload(snapshot, state_dir)
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                state_status_text._print_text_status(payload)

            self.assertEqual("Durable plan title", snapshot.plan_title)
            self.assertEqual("Durable plan title", payload["plan_title"])
            lines = buffer.getvalue().splitlines()
            # The headline: the title, where the plan stands, who it waits on.
            self.assertEqual(
                [
                    "Durable plan title",
                    "  0 of 1 sessions complete · not running; next is session 1",
                    "  Nothing needs you.",
                    "",
                ],
                lines[:4],
            )
            self.assertEqual(
                [
                    "Plan title: Durable plan title",
                    f"Plan: {plans_files.canonicalize_path(plan_dir)}",
                ],
                lines[4:6],
            )

    def test_inspect_plan_title_falls_back_to_directory_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "legacy-plan"
            write_plan(plan_dir, ("pending",))
            (plan_dir / "manifest.md").write_text("**Sessions**: 1\n", encoding="utf-8")

            snapshot = plans_snapshot.inspect_plan(plan_dir)

            self.assertEqual("legacy-plan", snapshot.plan_title)
