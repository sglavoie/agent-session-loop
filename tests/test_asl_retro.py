"""`asl retro`: corpus mining, decisions, plan matching and the CLI."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_session_loop import (
    cli,
    cli_defaults,
    retro,
    retro_decisions,
    retro_match,
    retro_models,
)
from tests.support_plans import write_plan

ASL_TEST_PORTABLE = True

#: The CLI reads the real clock, so the corpus is written relative to it too.
NOW = datetime.now(UTC).replace(microsecond=0)


def _at(days_ago: float, minutes: int = 0) -> str:
    return (NOW - timedelta(days=days_ago) + timedelta(minutes=minutes)).isoformat()


class _Corpus:
    """Writes plan state directories the way the runner's journal does."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._serial = 0

    def plan(self, name: str) -> _PlanJournal:
        digest = (name.encode("utf-8").hex() + "0" * 64)[:64]
        state_dir = self.root / digest
        state_dir.mkdir(parents=True, exist_ok=True)
        return _PlanJournal(state_dir / "events.jsonl", self)

    def serial(self) -> int:
        self._serial += 1
        return self._serial


class _PlanJournal:
    def __init__(self, path: Path, corpus: _Corpus) -> None:
        self.path = path
        self.corpus = corpus

    def event(self, event_name: str, created_at: str, **payload: Any) -> None:
        record = {"name": event_name, "created_at": created_at, "payload": payload}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")

    def check(
        self,
        *,
        cwd: str,
        argv: list[str],
        status: str,
        days_ago: float,
        duration: float = 10.0,
        reason: str | None = None,
        session: str = "1",
        name: str = "gate",
        run_id: str | None = None,
    ) -> str:
        serial = self.corpus.serial()
        run_id = run_id or f"run-{serial}"
        identity = {
            "run_id": run_id,
            "turn_index": serial,
            "session_id": session,
            "check_index": 0,
        }
        self.event(
            "verification_check_started",
            _at(days_ago),
            name=name,
            kind="command",
            argv=argv,
            cwd=cwd,
            **identity,
        )
        self.event(
            "verification_check_finished",
            _at(days_ago, 1),
            name=name,
            kind="command",
            status=status,
            duration_seconds=duration,
            failure_reason=reason if status == "fail" else None,
            finished_at=_at(days_ago, 1),
            **identity,
        )
        return run_id


def _check_pattern(report: retro_models.RetroReport, argv: list[str]) -> dict[str, Any]:
    for pattern in report.patterns:
        if pattern["family"] == "check" and pattern["key"]["argv"] == argv:
            return pattern
    raise AssertionError(f"no pattern for {argv}")


class RetroTestBase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.state_root = self.base / "state"
        self.state_root.mkdir()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.corpus = _Corpus(self.state_root)

    def collect(self, **kwargs: Any) -> retro_models.RetroReport:
        return retro.collect_retro(state_dir=self.state_root, now=NOW, **kwargs)


class RetroMiningTests(RetroTestBase):
    def test_a_check_that_fails_often_becomes_an_active_pattern(self) -> None:
        plan = self.corpus.plan("a")
        for index, status in enumerate(["fail", "pass", "fail", "fail", "pass"]):
            plan.check(
                cwd=str(self.repo),
                argv=["just", "test"],
                status=status,
                days_ago=10 - index,
                reason="command-failed",
            )

        pattern = _check_pattern(self.collect(), ["just", "test"])

        self.assertEqual(["fails-often"], pattern["signals"])
        self.assertEqual("active", pattern["status"])
        self.assertEqual(3, pattern["evidence"]["failures"])
        self.assertEqual(5, pattern["evidence"]["runs"])
        self.assertEqual({"command-failed": 3}, pattern["evidence"]["failure_reasons"])
        self.assertEqual(str(self.repo), pattern["repo"])
        self.assertTrue(pattern["advice"])
        self.assertEqual(
            retro_models.pattern_id(
                "check", retro_models.check_key(str(self.repo), ["just", "test"])
            ),
            pattern["id"],
        )

    def test_rare_failures_do_not_make_a_pattern(self) -> None:
        plan = self.corpus.plan("a")
        for index in range(10):
            plan.check(
                cwd=str(self.repo),
                argv=["just", "lint"],
                status="fail" if index in (2, 5) else "pass",
                days_ago=20 - index,
            )

        self.assertEqual((), self.collect().patterns)

    def test_a_check_whose_recent_runs_pass_is_settled(self) -> None:
        plan = self.corpus.plan("a")
        for index, status in enumerate(
            ["fail", "fail", "fail", "pass", "pass", "pass"]
        ):
            plan.check(
                cwd=str(self.repo),
                argv=["just", "test"],
                status=status,
                days_ago=10 - index,
            )

        pattern = _check_pattern(self.collect(), ["just", "test"])

        self.assertEqual("settled", pattern["status"])

    def test_slow_and_timed_out_checks_are_flagged(self) -> None:
        plan = self.corpus.plan("a")
        for index in range(3):
            plan.check(
                cwd=str(self.repo),
                argv=["pnpm", "test:e2e"],
                status="fail" if index == 0 else "pass",
                reason="command-timeout",
                duration=1200.0 + index,
                days_ago=5 - index,
            )

        pattern = _check_pattern(self.collect(), ["pnpm", "test:e2e"])

        self.assertEqual(["slow", "timed-out"], pattern["signals"])
        self.assertEqual(1, pattern["evidence"]["timeouts"])
        self.assertTrue(any("timeout_seconds" in line for line in pattern["advice"]))

    def test_an_exhausted_repair_budget_is_charged_to_the_failing_check(self) -> None:
        plan = self.corpus.plan("a")
        run_id = plan.check(
            cwd=str(self.repo),
            argv=["make", "check"],
            status="fail",
            days_ago=3,
            session="2",
            name="make-check",
        )
        plan.event(
            "run_paused",
            _at(3, 2),
            run_id=run_id,
            reason="verify-failed",
            details={
                "session_id": "2",
                "verification_repair_exhausted": True,
                "failures": [{"name": "make-check"}],
            },
        )

        pattern = _check_pattern(self.collect(), ["make", "check"])

        self.assertIn("repair-exhausted", pattern["signals"])
        self.assertEqual(1, pattern["evidence"]["repair_exhausted"])

    def test_events_before_the_window_are_ignored(self) -> None:
        plan = self.corpus.plan("a")
        for index in range(5):
            plan.check(
                cwd=str(self.repo),
                argv=["just", "test"],
                status="fail",
                days_ago=200 + index,
            )

        self.assertEqual((), self.collect(since_days=30).patterns)
        self.assertEqual(1, len(self.collect(since_days=400).patterns))

    def test_a_pause_recurring_across_plans_is_a_repository_pattern(self) -> None:
        for name, count in (("a", 2), ("b", 1)):
            plan = self.corpus.plan(name)
            plan.check(cwd=str(self.repo), argv=["true"], status="pass", days_ago=4)
            for index in range(count):
                plan.event(
                    "run_paused",
                    _at(4 - index),
                    run_id=f"{name}-{index}",
                    reason="not-loop-ready",
                    details={"repair_hints": [{"check_id": "env-git.dirty-worktree"}]},
                )

        (pattern,) = [p for p in self.collect().patterns if p["family"] == "pause"]

        self.assertEqual(
            {
                "reason": "not-loop-ready",
                "detail": "env-git.dirty-worktree",
                "repo": str(self.repo),
            },
            pattern["key"],
        )
        self.assertEqual(3, pattern["evidence"]["occurrences"])
        self.assertEqual(2, pattern["evidence"]["plans"])
        self.assertIn("dirty tree", pattern["advice"][0])

    def test_a_pause_in_one_plan_only_is_not_a_pattern(self) -> None:
        plan = self.corpus.plan("a")
        for index in range(5):
            plan.event("run_paused", _at(index), run_id=str(index), reason="blocked")

        self.assertEqual((), self.collect().patterns)

    def test_rejections_skip_verify_failures_the_check_family_explains(self) -> None:
        for name in ("a", "b", "c"):
            plan = self.corpus.plan(name)
            plan.event(
                "turn_rejected",
                _at(2),
                run_id=name,
                reason="verify-failed",
                guard="session-verification",
            )
            plan.event(
                "turn_rejected",
                _at(2),
                run_id=name,
                reason="no-status-change",
                guard="handoff",
            )

        patterns = self.collect().patterns

        self.assertEqual(["rejection"], [p["family"] for p in patterns])
        self.assertEqual("no-status-change", patterns[0]["key"]["reason"])
        self.assertIsNone(patterns[0]["repo"])

    def test_a_quiet_recurring_pause_settles(self) -> None:
        for name in ("a", "b", "c"):
            self.corpus.plan(name).event(
                "run_paused", _at(40), run_id=name, reason="blocked"
            )

        (pattern,) = self.collect().patterns

        self.assertEqual("settled", pattern["status"])


class RetroDecisionTests(RetroTestBase):
    def test_decisions_round_trip_and_can_be_forgotten(self) -> None:
        retro_decisions.record_decision(
            "check-1", "accepted", note="real", state_dir=self.state_root, now=NOW
        )
        retro_decisions.record_decision(
            "check-2", "dismissed", state_dir=self.state_root, now=NOW
        )

        loaded = retro_decisions.load_decisions(self.state_root)
        self.assertEqual("accepted", loaded["check-1"].decision)
        self.assertEqual("real", loaded["check-1"].note)
        self.assertEqual("dismissed", loaded["check-2"].decision)

        retro_decisions.record_decision("check-1", None, state_dir=self.state_root)
        self.assertEqual(
            ["check-2"], list(retro_decisions.load_decisions(self.state_root))
        )

    def test_a_linked_decisions_file_is_refused(self) -> None:
        target = self.base / "elsewhere.json"
        target.write_text('{"decisions": {}}', encoding="utf-8")
        path = retro_decisions.decisions_path(self.state_root)
        path.parent.mkdir(parents=True)
        os.symlink(target, path)

        with self.assertRaises(retro_decisions.DecisionsError):
            retro_decisions.load_decisions(self.state_root)
        with self.assertRaises(retro_decisions.DecisionsError):
            retro_decisions.record_decision("x", "accepted", state_dir=self.state_root)

    def test_unknown_decisions_are_refused(self) -> None:
        with self.assertRaises(retro_decisions.DecisionsError):
            retro_decisions.record_decision("x", "maybe", state_dir=self.state_root)


def _command_contract(name: str, argv: list[str], timeout: float = 3600) -> str:
    check = {"type": "command", "name": name, "argv": argv, "timeout_seconds": timeout}
    return "\n".join(
        [
            "## Completion Contract",
            "",
            "### Done when",
            "- done",
            "",
            "### Verify",
            "",
            "```json",
            json.dumps({"checks": [check]}),
            "```",
        ]
    )


class _MatchFixture(RetroTestBase):
    """A corpus with a flaky e2e gate, a slow build and a recurring pause."""

    def setUp(self) -> None:
        super().setUp()
        plan = self.corpus.plan("history")
        for index, status in enumerate(["fail", "fail", "pass", "fail"]):
            plan.check(
                cwd=str(self.repo),
                argv=["pnpm", "test:e2e"],
                status=status,
                duration=300.0,
                days_ago=6 - index,
            )
        for index in range(3):
            plan.check(
                cwd=str(self.repo),
                argv=["just", "build"],
                status="pass",
                duration=400.0,
                days_ago=6 - index,
            )
        for name in ("p1", "p2", "p3"):
            journal = self.corpus.plan(name)
            journal.check(cwd=str(self.repo), argv=["true"], status="pass", days_ago=2)
            journal.event("run_paused", _at(2), run_id=name, reason="blocked")
        self.plan_dir = self.base / "plan"

    def write(self, statuses: tuple[str, ...], contracts: dict[str, str]) -> None:
        write_plan(self.plan_dir, statuses, contracts_by_id=contracts)

    def match(
        self, decisions: dict[str, retro_decisions.Decision] | None = None, **kw: Any
    ) -> retro_match.PlanMatchReport:
        return retro_match.match_plan(
            self.plan_dir, self.repo, self.collect(), decisions or {}, **kw
        )


class RetroMatchTests(_MatchFixture):
    def test_exact_and_similar_commands_and_the_repository_match(self) -> None:
        self.write(
            ("pending", "pending"),
            {
                "1": _command_contract("e2e", ["pnpm", "test:e2e"]),
                "2": _command_contract(
                    "e2e-login", ["pnpm", "test:e2e", "--", "--grep", "login"]
                ),
            },
        )

        report = self.match()

        by_family = {m["family"]: m for m in report.matches}
        self.assertEqual({"check", "pause"}, set(by_family))
        check = by_family["check"]
        self.assertEqual("candidate", check["tier"])
        self.assertEqual("exact", check["match"])
        self.assertEqual(["1", "2"], check["sessions"])
        self.assertEqual(
            ["exact", "similar"], [row["match"] for row in check["checks"]]
        )
        self.assertEqual("repository", by_family["pause"]["match"])
        self.assertEqual(0, report.warning_count)
        self.assertEqual(2, report.candidate_count)

    def test_a_timeout_below_the_longest_observed_run_is_a_warning(self) -> None:
        self.write(
            ("pending",), {"1": _command_contract("build", ["just", "build"], 120)}
        )

        report = self.match()

        (risk,) = report.timeout_risks
        self.assertEqual("build", risk["name"])
        self.assertEqual(400.0, risk["observed_max_seconds"])
        self.assertIn("at least 600", risk["advice"])
        self.assertEqual(1, report.warning_count)

    def test_decisions_tier_and_hide_matches(self) -> None:
        self.write(("pending",), {"1": _command_contract("e2e", ["pnpm", "test:e2e"])})
        report = self.match()
        ids = {m["family"]: m["pattern_id"] for m in report.matches}
        decisions = {
            ids["check"]: retro_decisions.Decision(
                ids["check"], "accepted", "known flake", NOW.isoformat()
            ),
            ids["pause"]: retro_decisions.Decision(
                ids["pause"], "dismissed", None, NOW.isoformat()
            ),
        }

        report = self.match(decisions)

        self.assertEqual(["warning"], [m["tier"] for m in report.matches])
        self.assertEqual("known flake", report.matches[0]["decision_note"])
        self.assertEqual(1, report.hidden["dismissed"])
        shown_all = self.match(decisions, include_all=True)
        self.assertEqual(
            ["warning", "dismissed"], [m["tier"] for m in shown_all.matches]
        )

    def test_a_finished_plan_carries_no_matches(self) -> None:
        self.write(("complete",), {"1": _command_contract("e2e", ["pnpm", "test:e2e"])})

        report = self.match()

        self.assertEqual((), report.matches)
        self.assertEqual((), report.sessions_considered)

    def test_suggested_timeout_pads_and_clamps(self) -> None:
        self.assertEqual(60.0, retro_match.suggested_timeout(10))
        self.assertEqual(660.0, retro_match.suggested_timeout(402))
        self.assertEqual(3600.0, retro_match.suggested_timeout(5000))


class RetroCliTests(_MatchFixture):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_scan_check_accept_and_dismiss_round_trip(self) -> None:
        self.write(("pending",), {"1": _command_contract("e2e", ["pnpm", "test:e2e"])})
        state = ("--state-dir", str(self.state_root), "--since-days", "3650")

        code, out, _ = self.run_cli("retro", *state, "--json")
        self.assertEqual(0, code)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual("retro", payload["command"])
        check_id = next(p["id"] for p in payload["patterns"] if p["family"] == "check")

        code, out, _ = self.run_cli(
            "retro", "accept", check_id, "--note", "flaky e2e", *state, "--json"
        )
        self.assertEqual(0, code)
        self.assertEqual("accepted", json.loads(out)["decision"]["decision"])

        code, out, _ = self.run_cli(
            "retro",
            "check",
            str(self.plan_dir),
            "--cwd",
            str(self.repo),
            *state,
            "--json",
        )
        self.assertEqual(0, code)
        checked = json.loads(out)
        self.assertEqual("retro check", checked["command"])
        self.assertEqual(1, checked["warning_count"])
        self.assertEqual("flaky e2e", checked["matches"][0]["decision_note"])

        code, out, _ = self.run_cli(
            "retro", "check", str(self.plan_dir), "--cwd", str(self.repo), *state
        )
        self.assertEqual(0, code)
        self.assertIn("[WARNING]", out)
        self.assertIn("Summary: 1 warning(s), 1 candidate(s).", out)

        code, out, _ = self.run_cli("retro", "dismiss", check_id, *state)
        self.assertEqual(0, code)
        code, out, _ = self.run_cli("retro", *state)
        self.assertNotIn(check_id, out)
        self.assertIn("1 dismissed", out)

        code, out, _ = self.run_cli("retro", "forget", check_id, *state, "--json")
        self.assertEqual(0, code)
        self.assertIsNone(json.loads(out)["decision"])

    def test_accepting_an_unknown_pattern_is_refused(self) -> None:
        code, out, _ = self.run_cli(
            "retro",
            "accept",
            "check-nope",
            "--state-dir",
            str(self.state_root),
            "--json",
        )

        self.assertEqual(1, code)
        payload = json.loads(out)
        self.assertEqual("unknown-pattern", payload["reason"])

    def test_a_flag_before_the_leaf_is_kept(self) -> None:
        code, out, _ = self.run_cli(
            "retro", "--json", "--state-dir", str(self.state_root), "forget", "x"
        )

        self.assertEqual(0, code)
        self.assertEqual("retro forget", json.loads(out)["command"])

    def test_the_parser_default_window_mirrors_the_collector(self) -> None:
        self.assertEqual(
            retro_models.DEFAULT_SINCE_DAYS, cli_defaults._RETRO_DEFAULT_SINCE_DAYS
        )

    def test_a_non_positive_window_is_an_input_error(self) -> None:
        code, out, _ = self.run_cli(
            "retro", "--since-days", "0", "--state-dir", str(self.state_root), "--json"
        )

        self.assertEqual(1, code)
        self.assertEqual("input-error", json.loads(out)["reason"])


if __name__ == "__main__":
    unittest.main()
