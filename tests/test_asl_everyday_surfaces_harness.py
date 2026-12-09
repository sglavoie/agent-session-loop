"""Everyday-surface harness evidence and desktop notifications."""

from __future__ import annotations

import unittest
from typing import Any
from unittest import mock

from agent_session_loop import (
    desktop_notify,
    events,
    harness_compatibility,
    harness_compatibility_models,
    harness_local_evidence,
)
from tests.asl_everyday_surfaces_support import (
    TempDirCase,
    _register,
    _titled_plan,
)
from tests.support import write_plan

ASL_TEST_PORTABLE = True


class LocalHarnessEvidenceTests(TempDirCase):
    def _run(
        self, name: str, *, version: str, turns: int, reject_first: bool = False
    ) -> None:
        plan = self.tmp / "plans" / name
        write_plan(plan, ("pending",))
        entry = _register(
            self.state_dir,
            plan,
            run_id=name,
            readiness_gate={
                "findings": [
                    {
                        "category": "env-harness",
                        "detail": f"codex {version} is newer than the tested 0.1.0",
                    }
                ]
            },
            turns=[
                {
                    "run_id": name,
                    "session_id": str(index),
                    "turn_index": index,
                    "harness": "codex",
                    "returncode": 0,
                    "status_result": "complete",
                }
                for index in range(1, turns + 1)
            ]
            + [{"harness": "codex", "returncode": 1, "status_result": "blocked"}],
        )
        if reject_first:
            events.append_event(
                entry / events.EVENTS_FILE_NAME,
                events.Event(
                    events.TURN_REJECTED_EVENT,
                    {
                        "run_id": name,
                        "session_id": "1",
                        "turn_index": 1,
                        "reason": "verify-failed",
                    },
                ),
            )

    def test_completed_turns_on_the_exact_version_are_counted(self) -> None:
        self._run("one", version="0.9.0", turns=4, reject_first=True)
        self._run("two", version="0.9.0", turns=2)
        self._run("other-version", version="0.8.0", turns=7)
        evidence = harness_local_evidence.completed_turns(
            "codex", "0.9.0", state_dir=self.state_dir
        )
        self.assertEqual(
            {
                "completed_turns": 5,
                "runs": 2,
                "window_days": 30,
                "proven": False,
                "harness_turns": 16,
                "in_use": True,
            },
            evidence,
        )
        self.assertIn(
            "at least 5 turn(s) across 2 run(s)",
            harness_local_evidence.describe(evidence),
        )

    def test_enough_local_turns_turn_the_warning_into_ok(self) -> None:
        self._run("busy", version="0.9.0", turns=12)
        evidence = harness_local_evidence.completed_turns(
            "codex", "0.9.0", state_dir=self.state_dir
        )
        self.assertTrue(harness_local_evidence.proven(evidence))
        unknown = harness_compatibility_models.Compatibility(
            harness="codex",
            status="unknown",
            version="0.9.0",
            executable="/bin/codex",
            reason="newer-than-tested",
            detail="codex 0.9.0 is newer than the tested 0.1.0",
        )
        proven_text = harness_compatibility._format_text([unknown], {"codex": evidence})
        self.assertTrue(proven_text.lstrip().startswith("ok "), proven_text)
        self.assertIn("at least 12 turn(s)", proven_text)
        # Without that proof the same version is still a warning, and the
        # release gate's exit status never looks at local runs.
        unproven_text = harness_compatibility._format_text(
            [unknown], {"codex": {**(evidence or {}), "completed_turns": 3}}
        )
        self.assertTrue(unproven_text.lstrip().startswith("warn "), unproven_text)
        self.assertEqual(3, harness_compatibility.exit_code([unknown], strict=True))
        self.assertFalse(harness_local_evidence.proven(None))

    def test_a_harness_never_run_here_is_idle_not_a_warning(self) -> None:
        self._run("codex-only", version="0.9.0", turns=3)
        evidence = harness_local_evidence.completed_turns(
            "copilot", "1.0.105", state_dir=self.state_dir
        )
        assert evidence is not None
        self.assertFalse(evidence["in_use"])
        unknown = harness_compatibility_models.Compatibility(
            harness="copilot",
            status="unknown",
            version="1.0.105",
            executable="/bin/copilot",
            reason="newer-than-tested",
            detail="copilot 1.0.105 is newer than the tested 1.0.80",
        )
        text = harness_compatibility._format_text([unknown], {"copilot": evidence})
        self.assertTrue(text.lstrip().startswith("idle "), text)
        self.assertIn("has not run here in the last 30 days", text)
        # In use on another version, though, an unproven one still warns.
        used = harness_local_evidence.completed_turns(
            "codex", "0.9.9", state_dir=self.state_dir
        )
        codex = harness_compatibility_models.Compatibility(
            harness="codex",
            status="unknown",
            version="0.9.9",
            executable="/bin/codex",
            reason="newer-than-tested",
            detail="codex 0.9.9 is newer than the tested 0.1.0",
        )
        warned = harness_compatibility._format_text([codex], {"codex": used})
        self.assertTrue(warned.lstrip().startswith("warn "), warned)
        self.assertTrue(harness_local_evidence.in_use(None))

    def test_no_evidence_is_said_rather_than_implied(self) -> None:
        evidence = harness_local_evidence.completed_turns(
            "codex", "0.9.0", state_dir=self.state_dir
        )
        self.assertEqual(0, evidence["completed_turns"] if evidence else None)
        # An empty corpus means the harness never ran here at all.
        self.assertIn("has not run here", harness_local_evidence.describe(evidence))
        # In use, but with nothing completed on this exact version.
        self._run("other", version="0.8.0", turns=2)
        evidence = harness_local_evidence.completed_turns(
            "codex", "0.9.0", state_dir=self.state_dir
        )
        self.assertIn(
            "no turn has completed", harness_local_evidence.describe(evidence)
        )
        self.assertEqual("", harness_local_evidence.describe(None))
        self.assertIsNone(
            harness_local_evidence.completed_turns(
                "codex", None, state_dir=self.state_dir
            )
        )


class DesktopNotificationTests(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.plan = _titled_plan(self.tmp / "plan", "Ship the thing", ("complete",))

    def _payload(self, **fields: Any) -> dict[str, Any]:
        return {
            "plan_dir": str(self.plan),
            "ok": True,
            "paused": False,
            "duration_seconds": 600,
            "final_snapshot": {"next_pending": None},
            **fields,
        }

    def test_a_finished_plan_is_announced_after_an_unattended_run(self) -> None:
        self.assertEqual(
            ("ASL: Ship the thing", "Finished: every session is complete."),
            desktop_notify.message_for(self._payload(), supervised=True),
        )
        self.assertIsNone(
            desktop_notify.message_for(
                self._payload(duration_seconds=3), supervised=True
            )
        )

    def test_a_pause_only_a_person_can_clear_is_announced_at_once(self) -> None:
        payload = self._payload(
            ok=False,
            paused=True,
            pause_reason="blocked",
            pause_message="which API should stay?",
            duration_seconds=2,
        )
        self.assertEqual(
            ("ASL: Ship the thing", "Needs you: which API should stay?"),
            desktop_notify.message_for(payload, supervised=True),
        )

    def test_a_recoverable_pause_under_a_supervisor_stays_silent(self) -> None:
        payload = self._payload(
            ok=False, paused=True, pause_reason="verify-failed", pause_message="x"
        )
        self.assertIsNone(desktop_notify.message_for(payload, supervised=True))
        message = desktop_notify.message_for(payload, supervised=False)
        assert message is not None
        self.assertTrue(message[1].startswith("Paused:"))

    def test_a_dry_run_is_never_announced(self) -> None:
        self.assertIsNone(
            desktop_notify.message_for(self._payload(dry_run=True), supervised=False)
        )

    def test_the_environment_switch_turns_it_off(self) -> None:
        self.assertFalse(desktop_notify.enabled({desktop_notify.ENV_VAR: "0"}))
        self.assertTrue(desktop_notify.enabled({}))
        with mock.patch.object(desktop_notify.subprocess, "Popen") as popen:
            posted = desktop_notify.notify_run_outcome(
                self._payload(), supervised=True, env={desktop_notify.ENV_VAR: "0"}
            )
        self.assertFalse(posted)
        popen.assert_not_called()

    def test_text_reaches_osascript_as_arguments_never_as_script(self) -> None:
        with (
            mock.patch.object(desktop_notify.sys, "platform", "darwin"),
            mock.patch.object(
                desktop_notify.shutil, "which", return_value="/usr/bin/osascript"
            ),
            mock.patch.object(desktop_notify.subprocess, "Popen") as popen,
        ):
            posted = desktop_notify.notify_run_outcome(
                self._payload(), supervised=True, env={}
            )
        self.assertTrue(posted)
        argv = popen.call_args.args[0]
        self.assertEqual("/usr/bin/osascript", argv[0])
        self.assertEqual(
            ["Finished: every session is complete.", "ASL: Ship the thing"], argv[-2:]
        )
        self.assertNotIn("Ship the thing", " ".join(argv[:-2]))


if __name__ == "__main__":
    unittest.main()
