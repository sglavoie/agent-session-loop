"""`asl retro` plan matching and the CLI."""

from __future__ import annotations

from tests.asl_retro_support import (
    NOW,
    _command_contract,
    _MatchFixture,
    cli,
    cli_defaults,
    io,
    json,
    redirect_stderr,
    redirect_stdout,
    retro_decisions,
    retro_match,
    retro_models,
    unittest,
)

ASL_TEST_PORTABLE = True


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
