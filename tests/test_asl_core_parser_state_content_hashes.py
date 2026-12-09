"""Readiness and plan content hashes, and repository-aware completion contracts.

Split from tests/test_asl_core.py."""

from __future__ import annotations

import tempfile
from pathlib import Path

from agent_session_loop import (
    plans_content_hash,
    plans_models,
    plans_readiness,
)
from tests.asl_core_support import ParserAndStateTestsBase
from tests.support import (
    write_plan,
)


class ParserAndStateTests(ParserAndStateTestsBase):
    def test_stable_readiness_sha256_ignores_readiness_metadata_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))

            baseline = plans_content_hash.stable_readiness_sha256(plan_dir)

            plans_readiness.write_readiness_metadata(
                plan_dir,
                plans_models.ReadinessMetadata(
                    state="loop-ready",
                    readiness_sha256=baseline,
                    checked_at="2026-06-19T00:00:00Z",
                ),
            )
            self.assertEqual(
                baseline, plans_content_hash.stable_readiness_sha256(plan_dir)
            )

            plans_readiness.write_readiness_metadata(
                plan_dir,
                plans_models.ReadinessMetadata(
                    state="reviewed",
                    readiness_sha256="differenthash",
                    checked_at="2027-01-01T00:00:00Z",
                ),
            )
            self.assertEqual(
                baseline, plans_content_hash.stable_readiness_sha256(plan_dir)
            )

    def test_stable_readiness_sha256_changes_when_instructions_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))

            baseline = plans_content_hash.stable_readiness_sha256(plan_dir)

            session_path = plan_dir / "session-1.md"
            text = session_path.read_text(encoding="utf-8")
            session_path.write_text(
                text.replace("Instructions.", "Instructions changed."),
                encoding="utf-8",
            )

            self.assertNotEqual(
                baseline, plans_content_hash.stable_readiness_sha256(plan_dir)
            )

    def test_stable_readiness_sha256_tracks_expansion_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))

            baseline = plans_content_hash.stable_readiness_sha256(plan_dir)

            expansion = plan_dir / "session-1.expand.md"
            expansion.write_text("notes\n", encoding="utf-8")
            with_expansion = plans_content_hash.stable_readiness_sha256(plan_dir)
            self.assertNotEqual(baseline, with_expansion)

            expansion.write_text("notes changed\n", encoding="utf-8")
            self.assertNotEqual(
                with_expansion, plans_content_hash.stable_readiness_sha256(plan_dir)
            )

    def test_stable_readiness_sha256_ignores_parallel_validation_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))

            baseline = plans_content_hash.stable_readiness_sha256(plan_dir)

            validation = plan_dir / "parallel-validation.md"
            validation.write_text(
                "# Parallel Validation\n\nany content at all\n",
                encoding="utf-8",
            )
            self.assertEqual(
                baseline, plans_content_hash.stable_readiness_sha256(plan_dir)
            )

            validation.write_text(
                "# Parallel Validation\n\nentirely different content\n",
                encoding="utf-8",
            )
            self.assertEqual(
                baseline, plans_content_hash.stable_readiness_sha256(plan_dir)
            )

    def test_stable_readiness_sha256_ignores_legacy_parallel_sections(
        self,
    ) -> None:
        baseline_session = "\n".join(
            [
                "# Session 1: Test",
                "",
                "## Instructions",
                "",
                "Do the thing.",
                "",
                "## Handoff",
                "",
                "- **Status**: pending",
                "",
            ]
        )
        with_parallel_session = "\n".join(
            [
                "# Session 1: Test",
                "",
                "## Parallel Metadata",
                "",
                "- **Safety classification**: serial-required",
                "",
                "## Instructions",
                "",
                "Do the thing.",
                "",
                "## Handoff",
                "",
                "- **Status**: pending",
                "",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))
            session_path = plan_dir / "session-1.md"
            session_path.write_text(baseline_session, encoding="utf-8")
            baseline = plans_content_hash.stable_readiness_sha256(plan_dir)

            manifest_path = plan_dir / "manifest.md"
            manifest_path.write_text(
                manifest_path.read_text(encoding="utf-8")
                + "\n## Parallel Execution\n\nLegacy scheduling text.\n",
                encoding="utf-8",
            )
            self.assertEqual(
                baseline, plans_content_hash.stable_readiness_sha256(plan_dir)
            )

            session_path.write_text(with_parallel_session, encoding="utf-8")
            self.assertEqual(
                baseline, plans_content_hash.stable_readiness_sha256(plan_dir)
            )

    def test_plan_content_sha256_ignores_parallel_validation_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))

            baseline = plans_content_hash.plan_content_sha256(plan_dir)

            validation = plan_dir / "parallel-validation.md"
            validation.write_text("anything\n", encoding="utf-8")
            self.assertEqual(baseline, plans_content_hash.plan_content_sha256(plan_dir))

            validation.write_text("anything else\n", encoding="utf-8")
            self.assertEqual(baseline, plans_content_hash.plan_content_sha256(plan_dir))

    def test_plan_content_sha256_ignores_legacy_parallel_sections(self) -> None:
        baseline_session = "\n".join(
            [
                "# Session 1: Test",
                "",
                "## Instructions",
                "",
                "Do the thing.",
                "",
                "## Handoff",
                "",
                "- **Status**: pending",
                "",
            ]
        )
        with_parallel_session = "\n".join(
            [
                "# Session 1: Test",
                "",
                "## Parallel Metadata",
                "",
                "- **Safety classification**: serial-required",
                "",
                "## Instructions",
                "",
                "Do the thing.",
                "",
                "## Handoff",
                "",
                "- **Status**: pending",
                "",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))
            session_path = plan_dir / "session-1.md"
            session_path.write_text(baseline_session, encoding="utf-8")
            baseline = plans_content_hash.plan_content_sha256(plan_dir)

            manifest_path = plan_dir / "manifest.md"
            manifest_path.write_text(
                manifest_path.read_text(encoding="utf-8")
                + "\n## Parallel Execution\n\nLegacy scheduling text.\n",
                encoding="utf-8",
            )
            self.assertEqual(baseline, plans_content_hash.plan_content_sha256(plan_dir))

            session_path.write_text(with_parallel_session, encoding="utf-8")
            self.assertEqual(baseline, plans_content_hash.plan_content_sha256(plan_dir))

    def test_plan_content_sha256_ignores_readiness_bookkeeping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))
            baseline = plans_content_hash.plan_content_sha256(plan_dir)

            for state, checked_at in (
                ("loop-ready", "2026-06-19T00:00:00Z"),
                ("running", "2026-06-19T00:00:01Z"),
                ("complete", "2026-06-19T00:00:02Z"),
            ):
                plans_readiness.write_readiness_metadata(
                    plan_dir,
                    plans_models.ReadinessMetadata(
                        state=state,
                        readiness_sha256=plans_content_hash.stable_readiness_sha256(
                            plan_dir
                        ),
                        checked_at=checked_at,
                    ),
                )
                self.assertEqual(
                    baseline, plans_content_hash.plan_content_sha256(plan_dir)
                )

    def test_plan_content_sha256_still_moves_on_a_manifest_status_change(self) -> None:
        manifest = "\n".join(
            [
                "# Manifest",
                "",
                "| Session | Status |",
                "| --- | --- |",
                "| 1 | {status} |",
                "",
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            write_plan(plan_dir, ("pending",))
            manifest_path = plan_dir / "manifest.md"
            manifest_path.write_text(
                manifest.format(status="pending"), encoding="utf-8"
            )
            baseline = plans_content_hash.plan_content_sha256(plan_dir)
            readiness_baseline = plans_content_hash.stable_readiness_sha256(plan_dir)

            manifest_path.write_text(
                manifest.format(status="complete"), encoding="utf-8"
            )
            self.assertNotEqual(
                baseline, plans_content_hash.plan_content_sha256(plan_dir)
            )
            self.assertEqual(
                readiness_baseline, plans_content_hash.stable_readiness_sha256(plan_dir)
            )
