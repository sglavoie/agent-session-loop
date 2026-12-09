"""Supervisor-guide text, JSON and route contract tests."""

from __future__ import annotations

import io
import json
import re
import unittest
from contextlib import redirect_stdout

from agent_session_loop import (
    cli,
    harnesses,
    supervisor_guide,
)


class SupervisorGuideContractTests(unittest.TestCase):
    def test_supervisor_guide_text_and_json_carry_equivalent_commands(self) -> None:
        parser = cli.build_parser()
        handler = cli.resolve_handler(parser.parse_args(["supervisor-guide"]))

        json_out = io.StringIO()
        with redirect_stdout(json_out):
            self.assertEqual(
                0,
                handler(
                    parser.parse_args(
                        ["supervisor-guide", "--harness", "codex", "--json"]
                    )
                ),
            )
        payload = json.loads(json_out.getvalue())

        text_out = io.StringIO()
        with redirect_stdout(text_out):
            self.assertEqual(
                0,
                handler(parser.parse_args(["supervisor-guide", "--harness", "codex"])),
            )
        text = text_out.getvalue()

        self.assertTrue(payload["ok"])
        self.assertEqual("supervisor-guide", payload["command"])
        self.assertEqual("codex", payload["selected_harness"])
        self.assertEqual(
            {"codex": "$asl asl run PLAN_DIR"},
            payload["skills"][0]["invocations"],
        )
        self.assertEqual(
            [
                "supervise",
                "reply",
                "resolve-continue",
                "resolve-pause",
                "guidance",
                "guard",
                "redirect",
                "redirect-status",
                "recover-conversation",
                "acknowledge-external-changes",
                "run-history",
                "status",
                "read-result",
            ],
            [operation["name"] for operation in payload["operations"]],
        )
        self.assertIn(
            "--supervision-id SUPERVISION_ID --json --detach",
            payload["helper"]["launch"],
        )
        self.assertIn("--reply-stdin --detach", payload["helper"]["resume"])
        note = payload["helper"]["note"]
        self.assertIn("result_path", note)
        self.assertIn("<skill-dir>", payload["helper"]["path"])
        self.assertIn("<skill-dir> is the installed asl skill directory", note)
        self.assertIn("SKILL.md", note)

        commands = [
            payload["helper"]["launch"],
            payload["helper"]["resume"],
            *(operation["command"] for operation in payload["operations"]),
            *payload["leaf_help"],
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertIn(command, text)

    def test_supervisor_guide_names_every_placeholder_its_commands_use(
        self,
    ) -> None:
        payload = supervisor_guide.guide_payload(harness="codex")
        named = {
            word
            for placeholder in payload["placeholders"]
            for word in placeholder.split()
        }
        commands = [
            payload["helper"]["launch"],
            payload["helper"]["resume"],
            *(operation["command"] for operation in payload["operations"]),
        ]
        for command in commands:
            for word in re.findall(r"(?<![\w<-])[A-Z][A-Z_]*[A-Z](?![\w>])", command):
                with self.subTest(command=command, word=word):
                    self.assertIn(word, named)
        self.assertIn("CMD ARG ...", payload["placeholders"])

    def test_supervisor_guide_guidance_route_waits_for_a_delivery_verdict(
        self,
    ) -> None:
        """The generated command has to be the one that reports reality.

        A supervisor who follows the guide verbatim must end up asking whether
        the guidance was delivered, not just whether it was appended -- and the
        description must not promise that guidance can enforce anything.
        """
        payload = supervisor_guide.guide_payload(harness="codex")
        [guidance] = [
            operation
            for operation in payload["operations"]
            if operation["name"] == "guidance"
        ]

        self.assertEqual(
            "asl inbox guidance PLAN_DIR --text GUIDANCE_TEXT --wait-delivered --json",
            guidance["command"],
        )
        self.assertIn("delivered live", guidance["description"])
        self.assertIn("queued but not delivered", guidance["description"])
        self.assertIn("only a guard enforces", guidance["description"])
        self.assertNotIn("sent", guidance["description"])
        self.assertIn(guidance["command"], supervisor_guide.render_text(payload))

    def test_supervisor_guide_offers_the_enforcing_lever_next_to_the_advisory_one(
        self,
    ) -> None:
        """Guidance and guards sit together, and say which one enforces.

        A supervisor reading only this route has to be able to tell the two
        apart without being told the third thing -- that a guard still does not
        cancel the turn in flight.
        """
        payload = supervisor_guide.guide_payload(harness="codex")
        names = [operation["name"] for operation in payload["operations"]]
        self.assertEqual(names.index("guidance") + 1, names.index("guard"))
        [guard] = [
            operation
            for operation in payload["operations"]
            if operation["name"] == "guard"
        ]

        self.assertIn("--deny-command", guard["command"])
        self.assertIn("--protect-path", guard["command"])
        self.assertIn("--wait", guard["command"])
        self.assertIn("turn-start", guard["description"])
        self.assertIn("asl control abort", guard["description"])
        self.assertIn(guard["command"], supervisor_guide.render_text(payload))

    def test_supervisor_guide_selects_or_offers_every_harness_candidate(self) -> None:
        detected = supervisor_guide.guide_payload(env={"CLAUDECODE": "1"})
        self.assertEqual("claude", detected["selected_harness"])
        self.assertEqual(
            {"claude": "/asl asl run PLAN_DIR"},
            detected["skills"][0]["invocations"],
        )

        explicit = supervisor_guide.guide_payload(
            harness="copilot", env={"CLAUDECODE": "1"}
        )
        self.assertEqual("copilot", explicit["selected_harness"])
        self.assertEqual(
            {"copilot": "/asl asl run PLAN_DIR"},
            explicit["skills"][0]["invocations"],
        )

        for label, env in (
            ("ambiguous", {"CLAUDECODE": "1", "CODEX_HOME": "/tmp"}),
            ("undetected", {}),
        ):
            with self.subTest(detection=label):
                payload = supervisor_guide.guide_payload(env=env)
                invocations = payload["skills"][0]["invocations"]

                self.assertIsNone(payload["selected_harness"])
                self.assertEqual(list(harnesses.HARNESS_NAMES), list(invocations))
                for name, invocation in invocations.items():
                    self.assertTrue(
                        invocation.startswith(harnesses.skill_prefixes()[name]),
                        invocation,
                    )


if __name__ == "__main__":
    unittest.main()
