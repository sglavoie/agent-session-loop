"""Resume-overlay tests for `agent_session_loop.run_entry_resume`.

Explicit flags win; a dest the persisted block omits is skipped. The extraction,
seam and admission contracts of the same boundary live in
`tests/test_asl_run_entry.py` and `tests/test_asl_run_entry_admission.py`.
"""

from __future__ import annotations

import unittest

from agent_session_loop import run_entry_resume, run_flag_spec
from tests.support_asl_run_entry import EntryFixture
from tests.support_base import parse_cli_args as _parse

ASL_TEST_PORTABLE = True


class ResumeOverlayTests(unittest.TestCase):
    """Explicit flags win; a dest the persisted block omits is skipped."""

    def test_external_data_roots_resume_and_explicit_roots_replace_them(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        fixture.write_state_payload(
            {"run_config": {"external_write_root": ["/old/trial"]}}
        )
        tokens = fixture.tokens("--resume")
        args = run_entry_resume._apply_resume_config(_parse(tokens), tokens[1:])
        self.assertEqual(["/old/trial"], args.external_write_root)
        self.assertEqual(["/old/trial"], args._restored_external_write_roots)
        tokens = fixture.tokens("--resume", "--external-write-root", "/new/trial")
        args = run_entry_resume._apply_resume_config(_parse(tokens), tokens[1:])
        self.assertEqual(["/new/trial"], args.external_write_root)
        self.assertEqual([], args._restored_external_write_roots)

    def test_the_overlay_dests_are_derived_from_the_flag_spec(self) -> None:
        expected: list[str] = []
        excluded = run_entry_resume._RESUME_OVERLAY_EXCLUDED_DESTS
        for flag in run_flag_spec.RUN_FLAG_SPEC:
            if flag.positional or flag.dest in excluded:
                continue
            if flag.dest not in expected:
                expected.append(flag.dest)
        self.assertEqual(tuple(expected), run_entry_resume._RESUME_OVERLAY_DESTS)
        self.assertEqual(
            run_entry_resume._resume_overlay_dests(),
            run_entry_resume._RESUME_OVERLAY_DESTS,
        )

    def test_a_persisted_flag_is_restored_and_an_explicit_one_wins(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        fixture.write_state_payload(
            {"run_config": {"note": "from-state", "timeout": 4242}}
        )
        tokens = fixture.tokens("--resume", "--note", "from-argv")
        args = run_entry_resume._apply_resume_config(_parse(tokens), tokens[1:])
        self.assertEqual("from-argv", args.note)
        self.assertEqual(4242, args.timeout)

    def test_a_dest_the_persisted_block_omits_is_left_at_its_default(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        fixture.write_state_payload({"run_config": {}})
        tokens = fixture.tokens("--resume")
        default = _parse(fixture.tokens()).note
        args = run_entry_resume._apply_resume_config(_parse(tokens), tokens[1:])
        # Skipped silently rather than refused, which is exactly why
        # `run_payloads._run_config_payload` has to seed every overlay dest.
        self.assertEqual(default, args.note)

    def test_resume_never_rehydrates_the_fresh_conversation_authorization(
        self,
    ) -> None:
        # `--fresh-conversation` authorizes discarding one agent's accumulated
        # context, once. A resume that restored it from persisted state would
        # make every later resume of that run start over silently, so the dest
        # is excluded from the overlay and the payload writes no key for it --
        # this pins the behaviour even against a state file that carries one.
        fixture = EntryFixture(self, ("pending",))
        fixture.write_state_payload({"run_config": {"fresh_conversation": True}})
        tokens = fixture.tokens("--resume")
        args = run_entry_resume._apply_resume_config(_parse(tokens), tokens[1:])
        self.assertFalse(args.fresh_conversation)
        self.assertNotIn("fresh_conversation", run_entry_resume._RESUME_OVERLAY_DESTS)

    def test_the_deprecated_cap_alias_marks_the_canonical_dest_explicit(self) -> None:
        explicit = run_entry_resume._explicit_resume_dests(
            ["run", "plan-dir", "--max-review-fix-plans", "9"]
        )
        self.assertIn("max_review_fix_plans", explicit)
        self.assertIn("max_review_fix_cycles", explicit)

    def test_the_run_subcommand_name_is_stripped_from_the_tokens(self) -> None:
        self.assertEqual(
            ["plan-dir", "--json"],
            run_entry_resume._resume_run_tokens(["run", "plan-dir", "--json"]),
        )
        self.assertEqual(
            ["plan-dir"], run_entry_resume._resume_run_tokens(["plan-dir"])
        )

    def test_state_that_cannot_be_read_or_parsed_reads_as_absent(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        plan_dir, state_dir = str(fixture.plan_dir), str(fixture.state_dir)
        self.assertIsNone(run_entry_resume._load_resume_state(plan_dir, state_dir))
        path = fixture.write_state_payload({})
        path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(run_entry_resume._load_resume_state(plan_dir, state_dir))
        # Bytes that are not UTF-8 fail while reading, before any JSON parse,
        # and used to escape as UnicodeDecodeError instead of reading as absent.
        path.write_bytes(b'{"run_config": "\xff\xfe"}')
        self.assertIsNone(run_entry_resume._load_resume_state(plan_dir, state_dir))

    def test_a_non_utf8_state_is_reported_as_resume_unavailable(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        fixture.write_state_payload({}).write_bytes(b"\xff\xfe\x00")
        code, payload = fixture.run("--resume")
        self.assertEqual(1, code)
        self.assertEqual("resume-unavailable", payload["reason"])
        self.assertEqual([], fixture.calls)

    def test_a_resume_with_no_usable_config_hands_back_a_runnable_command(
        self,
    ) -> None:
        fixture = EntryFixture(self, ("pending",))
        tokens = fixture.tokens("--resume")
        with self.assertRaises(run_entry_resume._ResumeUnavailable) as caught:
            run_entry_resume._apply_resume_config(_parse(tokens), tokens[1:])
        self.assertIn("asl run", caught.exception.command)
        self.assertIn(str(fixture.plan_dir), caught.exception.command)

        # State that predates `run_config` refuses too, but reconstructs from
        # the top-level fields the state document has always written.
        fixture.write_state_payload({"harness": "codex", "effort": "high"})
        with self.assertRaises(run_entry_resume._ResumeUnavailable) as legacy:
            run_entry_resume._apply_resume_config(_parse(tokens), tokens[1:])
        self.assertIn("--harness codex", legacy.exception.command)
        self.assertIn("--effort high", legacy.exception.command)

    def test_the_refusal_is_reported_rather_than_raised_to_the_caller(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        code, payload = fixture.run("--resume")
        self.assertEqual(1, code)
        self.assertEqual("resume-unavailable", payload["reason"])
        self.assertIn("asl run", payload["resume_command"])
        self.assertEqual([], fixture.calls)


if __name__ == "__main__":
    unittest.main()
