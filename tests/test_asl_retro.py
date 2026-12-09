"""`asl retro`: corpus mining, decisions, plan matching and the CLI."""

from __future__ import annotations

from tests.asl_retro_support import (
    NOW,
    RetroTestBase,
    _at,
    _check_pattern,
    os,
    retro_decisions,
    retro_models,
)

ASL_TEST_PORTABLE = True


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
