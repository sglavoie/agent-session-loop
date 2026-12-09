"""Expansion exact factual corrections.

Split from tests/test_asl_prepare_expansion_renderer.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    prepare_corrections,
    prepare_models,
    prepare_parsing,
)
from tests.support import (
    _validator_payload,
    _write_prepare_plan,
)


class ExpansionCorrectionTests(unittest.TestCase):
    """Exact factual corrections applied while rendering expansions."""

    def _validation(
        self, **session_overrides: object
    ) -> prepare_models.PrepareValidation:
        return prepare_parsing.parse_validator_output(
            _validator_payload(**session_overrides)
        )

    def _corrections_validation(
        self, corrections: list[dict]
    ) -> prepare_models.PrepareValidation:
        return self._validation(corrections=corrections)

    def test_correction_applies_on_exactly_one_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "Update the retry helper in `foo/bar.py`",
                        "replacement_text": "Update the retry helper in `foo/baz.py`",
                        "reason": "file moved",
                    }
                ]
            )

            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(1, len(outcomes))
            self.assertEqual(prepare_models.CORRECTION_APPLIED, outcomes[0].status)
            text = (plan_dir / "session-1.md").read_text(encoding="utf-8")
            self.assertIn("`foo/baz.py` to use `load_config`", text)
            # Contract and handoff occurrences of the old path are untouched.
            self.assertIn("The helper in `foo/bar.py` passes tests.", text)
            self.assertIn("remember `foo/bar.py` cleanup", text)

    def test_correction_is_idempotent_on_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "Update the retry helper in `foo/bar.py`",
                        "replacement_text": "Update the retry helper in `foo/baz.py`",
                        "reason": "file moved",
                    }
                ]
            )

            prepare_corrections.apply_corrections(plan_dir, validation)
            text_after_first = (plan_dir / "session-1.md").read_text(encoding="utf-8")
            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(
                prepare_models.CORRECTION_ALREADY_APPLIED, outcomes[0].status
            )
            self.assertEqual(
                text_after_first,
                (plan_dir / "session-1.md").read_text(encoding="utf-8"),
            )

    def test_correction_extending_its_expected_text_is_idempotent(self) -> None:
        # The replacement still contains the expected text once applied, so a
        # rerun must not apply it again and grow the text on every resume.
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "Update the retry helper in `foo/bar.py`",
                        "replacement_text": (
                            "Update the retry helper in `foo/bar.py` "
                            "(and its test `tests/test_bar.py`)"
                        ),
                        "reason": "the test also needs updating",
                    }
                ]
            )

            first = prepare_corrections.apply_corrections(plan_dir, validation)
            text_after_first = (plan_dir / "session-1.md").read_text(encoding="utf-8")
            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(prepare_models.CORRECTION_APPLIED, first[0].status)
            self.assertEqual(
                prepare_models.CORRECTION_ALREADY_APPLIED, outcomes[0].status
            )
            self.assertEqual(
                text_after_first,
                (plan_dir / "session-1.md").read_text(encoding="utf-8"),
            )

    def test_ambiguous_correction_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            before = (plan_dir / "session-1.md").read_text(encoding="utf-8")
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "`foo/bar.py`",
                        "replacement_text": "`foo/baz.py`",
                        "reason": "file moved",
                    }
                ]
            )

            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(prepare_models.CORRECTION_BLOCKED, outcomes[0].status)
            self.assertEqual(prepare_models.BLOCKER_AMBIGUOUS, outcomes[0].blocker)
            self.assertEqual(
                before, (plan_dir / "session-1.md").read_text(encoding="utf-8")
            )

    def test_unknown_text_correction_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "text that never existed",
                        "replacement_text": "anything",
                        "reason": "r",
                    }
                ]
            )

            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(prepare_models.CORRECTION_BLOCKED, outcomes[0].status)
            self.assertEqual(prepare_models.BLOCKER_NOT_FOUND, outcomes[0].blocker)

    def test_contract_body_correction_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            before = (plan_dir / "session-1.md").read_text(encoding="utf-8")
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "The helper in `foo/bar.py` passes tests.",
                        "replacement_text": "The helper in `foo/baz.py` passes tests.",
                        "reason": "file moved",
                    }
                ]
            )

            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(prepare_models.CORRECTION_BLOCKED, outcomes[0].status)
            self.assertEqual(prepare_models.BLOCKER_CONTRACT_BODY, outcomes[0].blocker)
            self.assertEqual(
                before, (plan_dir / "session-1.md").read_text(encoding="utf-8")
            )

    def test_handoff_body_correction_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "remember `foo/bar.py` cleanup",
                        "replacement_text": "remember `foo/baz.py` cleanup",
                        "reason": "file moved",
                    }
                ]
            )

            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(prepare_models.CORRECTION_BLOCKED, outcomes[0].status)
            self.assertEqual(prepare_models.BLOCKER_HANDOFF_BODY, outcomes[0].blocker)

    def test_handoff_body_stays_blocked_below_form_feeds_in_the_prose(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            session_path = plan_dir / "session-1.md"
            # Each form feed is a line break to str.splitlines but not to a
            # "\n" count, so three of them once shifted the Handoff range
            # past its own Status line. The section between the contract and
            # the Handoff keeps the shifted contract range from covering it.
            text = (
                session_path.read_text(encoding="utf-8")
                .replace("to use `load_config`.", "to use\x0c`load_config`\x0c.\x0c")
                .replace(
                    "## Handoff", "## Notes\n\nSee the retry helper.\n\n## Handoff"
                )
            )
            session_path.write_text(text, encoding="utf-8")
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "- **Status**: pending",
                        "replacement_text": "- **Status**: complete",
                        "reason": "already done",
                    }
                ]
            )

            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(prepare_models.CORRECTION_BLOCKED, outcomes[0].status)
            self.assertEqual(prepare_models.BLOCKER_HANDOFF_BODY, outcomes[0].blocker)
            self.assertEqual(text, session_path.read_text(encoding="utf-8"))

    def test_heading_correction_is_blocked_as_structural(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "## Completion Contract",
                        "replacement_text": "## Different Section",
                        "reason": "restructure",
                    }
                ]
            )

            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(prepare_models.CORRECTION_BLOCKED, outcomes[0].status)
            self.assertEqual(prepare_models.BLOCKER_STRUCTURAL, outcomes[0].blocker)

    def test_multiple_corrections_to_one_file_compose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            _write_prepare_plan(plan_dir)
            validation = self._corrections_validation(
                [
                    {
                        "expected_text": "Update the retry helper in `foo/bar.py`",
                        "replacement_text": "Update the retry helper in `foo/baz.py`",
                        "reason": "file moved",
                    },
                    {
                        "expected_text": "to use `load_config`.",
                        "replacement_text": "to use `load_settings`.",
                        "reason": "renamed",
                    },
                ]
            )

            outcomes = prepare_corrections.apply_corrections(plan_dir, validation)

            self.assertEqual(
                [prepare_models.CORRECTION_APPLIED, prepare_models.CORRECTION_APPLIED],
                [outcome.status for outcome in outcomes],
            )
            text = (plan_dir / "session-1.md").read_text(encoding="utf-8")
            self.assertIn(
                "Update the retry helper in `foo/baz.py` to use `load_settings`.",
                text,
            )
