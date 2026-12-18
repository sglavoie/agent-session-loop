"""Decoding a harness's JSON stream lines into writable text."""

from __future__ import annotations

import unittest

from agent_session_loop import harness_claude, harness_json

ASL_TEST_PORTABLE = True


class DecodeHarnessLineTests(unittest.TestCase):
    """A decoded line holds only text a strict UTF-8 write accepts."""

    def test_a_lone_surrogate_anywhere_becomes_a_replacement_character(self) -> None:
        line = '{"a\\udc00": ["cut \\ud83d", {"b": "\\uDE00 end"}], "n": 1}'

        decoded = harness_json.decode_harness_line(line)

        self.assertEqual(
            {"a\ufffd": ["cut \ufffd", {"b": "\ufffd end"}], "n": 1}, decoded
        )

    def test_a_surrogate_pair_is_kept_as_the_character_it_spells(self) -> None:
        self.assertEqual(
            {"text": "hi \U0001f600"},
            harness_json.decode_harness_line('{"text": "hi \\ud83d\\ude00"}'),
        )

    def test_pathological_nesting_reads_as_a_malformed_line(self) -> None:
        with self.assertRaises(ValueError):
            harness_json.decode_harness_line("[" * 1_000_000)


class ClaudeStreamDecodingTests(unittest.TestCase):
    """The Claude renderer survives lines its decoder used to pass through."""

    def test_assistant_snapshot_before_block_stop_does_not_echo_delta(self) -> None:
        processor = harness_claude._ClaudeStreamJsonOutputProcessor()
        rendered = processor.process_chunk(
            "stdout",
            '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Checking."}}}\n'
            '{"type":"assistant","message":{"content":"Checking."}}\n'
            '{"type":"stream_event","event":{"type":"content_block_stop"}}\n',
        )
        self.assertEqual("claude text: Checking.\n", rendered)

    def test_a_lone_surrogate_renders_as_writable_text(self) -> None:
        processor = harness_claude._ClaudeStreamJsonOutputProcessor()

        rendered = processor.process_chunk(
            "stdout", '{"type": "system", "subtype": "init", "model": "op\\ud83d"}\n'
        )

        rendered.encode("utf-8")
        self.assertEqual("op\ufffd", processor.observed_model)

    def test_an_over_deep_line_is_passed_through_as_plain_text(self) -> None:
        processor = harness_claude._ClaudeStreamJsonOutputProcessor()
        line = "[" * 1_000_000

        self.assertEqual(f"{line}\n", processor.process_chunk("stdout", f"{line}\n"))

    def test_a_unicode_line_separator_inside_a_string_does_not_tear_the_record(
        self,
    ) -> None:
        # Node's JSON.stringify leaves U+2028, U+2029 and U+0085 unescaped.
        processor = harness_claude._ClaudeStreamJsonOutputProcessor()
        echo = (
            '{"type": "user", "message": {"role": "user", '
            '"content": "SECRET one\u2028two\u2029three"}}\n'
        )
        result = (
            '{"type": "result", "subtype": "success", "is_error": false, '
            '"result": "done\u0085ok", "num_turns": 1}\r\n'
        )

        self.assertNotIn("SECRET", processor.process_chunk("stdout", echo))
        processor.process_chunk("stdout", result)

        self.assertTrue(processor.final_result_seen)
        self.assertEqual(
            "done\u0085ok\n",
            processor.last_message(stdout="", stderr="", last_message_path=None),
        )


if __name__ == "__main__":
    unittest.main()
