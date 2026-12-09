# mypy: disable-error-code="name-defined,attr-defined,no-redef"
# ruff: noqa: E402, F403, F405, I001
from . import test_asl_baseline_shared as _shared

globals().update(
    {name: value for name, value in vars(_shared).items() if not name.startswith("__")}
)
from .test_asl_baseline_shared import *
from .support_base import load_section_tests
from .asl_baseline_section_contract import *
from .asl_baseline_section_cache import *


class BaselineCliTests(unittest.TestCase):
    def test_explicit_timeout_replaces_default_cap_and_records_usable_evidence(self):
        from agent_session_loop import preflight

        cases = (
            (900, (), 120, 120),
            (900, ("--per-check-timeout", "300"), 300, 300),
            (240, ("--per-check-timeout", "300"), 240, 240),
            (900, ("--per-check-timeout", "50"), 50, 50),
            (900, ("--per-check-timeout", "900"), 600, 600),
            (
                3600,
                ("--per-check-timeout", "3600", "--total-timeout", "7200"),
                3600,
                7200,
            ),
            (
                900,
                ("--per-check-timeout", "300", "--total-timeout", "150"),
                150,
                150,
            ),
        )
        for contract_timeout, extra, check_budget, total_budget in cases:
            with (
                self.subTest(extra=extra, contract_timeout=contract_timeout),
                tempfile.TemporaryDirectory() as tmp,
            ):
                plan_dir = Path(tmp) / "plan"
                repo_root = Path(tmp) / "repo"
                repo_root.mkdir()
                write_plan(
                    plan_dir,
                    ("pending",),
                    contracts_by_id={
                        "1": _contract_block(
                            json.dumps(
                                {
                                    "type": "command",
                                    "argv": [sys.executable, "-c", "pass"],
                                    "timeout_seconds": contract_timeout,
                                    "baseline_expectation": "pass",
                                }
                            )
                        )
                    },
                )

                completed = self._run_baseline(plan_dir, repo_root, extra=extra)

                self.assertEqual(0, completed.returncode, completed.stderr)
                payload = json.loads(completed.stdout)
                self.assertEqual(total_budget, payload["total_budget_seconds"])
                check = payload["checks"][0]
                self.assertEqual(check_budget, check["budget_seconds"])
                cache = baseline_cache.BaselineCache.load(
                    plan_dir / baseline_cache.BASELINE_RESULTS_FILENAME
                )
                self.assertEqual(
                    check_budget, cache.get(check["key"]).result["budget_seconds"]
                )
                report = preflight.run_preflight(plan_dir, cwd=repo_root)
                self.assertEqual(
                    [],
                    [
                        finding
                        for finding in report.findings
                        if finding.category.startswith("baseline-")
                    ],
                )

    def _run_baseline(
        self,
        plan_dir: Path,
        cwd: Path,
        *,
        json_output: bool = True,
        extra: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        argv = [
            sys.executable,
            "-m",
            "agent_session_loop",
            "baseline",
            str(plan_dir),
            "--cwd",
            str(cwd),
            *extra,
        ]
        if json_output:
            argv.append("--json")
        return subprocess.run(
            argv,
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_baseline_records_pass_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={
                    "1": _command_contract('["true"]', expectation="pass")
                },
            )

            completed = self._run_baseline(plan_dir, repo_root)

            self.assertEqual(0, completed.returncode, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual("ok", payload["reason"])
            self.assertEqual(1, payload["check_count"])
            self.assertTrue(payload["all_satisfied"])
            self.assertEqual(1, payload["satisfied_count"])
            check = payload["checks"][0]
            self.assertEqual("pass", check["expectation"])
            self.assertEqual("pass", check["status"])
            self.assertTrue(check["satisfied"])
            results_path = plan_dir / baseline_cache.BASELINE_RESULTS_FILENAME
            self.assertTrue(results_path.exists())
            cache = baseline_cache.BaselineCache.load(results_path)
            self.assertEqual(1, len(cache))

    def test_baseline_flags_unexpected_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={
                    "1": _command_contract('["false"]', expectation="pass")
                },
            )

            completed = self._run_baseline(plan_dir, repo_root)

            self.assertEqual(1, completed.returncode)
            payload = json.loads(completed.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual("baseline-unsatisfied", payload["reason"])
            self.assertFalse(payload["all_satisfied"])
            check = payload["checks"][0]
            self.assertEqual("fail", check["status"])
            self.assertFalse(check["satisfied"])

    def test_baseline_expected_fail_is_satisfied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={
                    "1": _command_contract('["false"]', expectation="fail")
                },
            )

            completed = self._run_baseline(plan_dir, repo_root)

            self.assertEqual(0, completed.returncode, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertEqual("ok", payload["reason"])
            check = payload["checks"][0]
            self.assertEqual("fail", check["expectation"])
            self.assertEqual("fail", check["status"])
            self.assertTrue(check["satisfied"])

    def test_baseline_with_only_skip_checks_reports_no_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            (repo_root / "target.txt").write_text("ok\n", encoding="utf-8")
            write_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={
                    "1": _contract_block(
                        '{"type": "file_exists", "path": "target.txt", '
                        '"name": "target"}'
                    )
                },
            )

            completed = self._run_baseline(plan_dir, repo_root)

            self.assertEqual(0, completed.returncode, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual("no-baseline-checks", payload["reason"])
            self.assertEqual(0, payload["check_count"])
            # No evidence needed, but the store is still written (empty).
            self.assertTrue(
                (plan_dir / baseline_cache.BASELINE_RESULTS_FILENAME).exists()
            )

    def test_baseline_deduplicates_equivalent_checks_across_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending", "pending"),
                contracts_by_id={
                    "1": _command_contract(
                        '["true"]', session="1", name="shared", expectation="pass"
                    ),
                    "2": _command_contract(
                        '["true"]', session="2", name="shared", expectation="pass"
                    ),
                },
            )

            completed = self._run_baseline(plan_dir, repo_root)

            self.assertEqual(0, completed.returncode, completed.stderr)
            payload = json.loads(completed.stdout)
            # Two sessions, one equivalent recipe -> a single deduplicated entry.
            self.assertEqual(1, payload["check_count"])
            cache = baseline_cache.BaselineCache.load(
                plan_dir / baseline_cache.BASELINE_RESULTS_FILENAME
            )
            self.assertEqual(1, len(cache))

    def test_baseline_text_output_lists_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={
                    "1": _command_contract('["true"]', expectation="pass")
                },
            )

            completed = self._run_baseline(plan_dir, repo_root, json_output=False)

            self.assertEqual(0, completed.returncode, completed.stderr)
            self.assertIn("Baseline checks: 1", completed.stdout)
            self.assertIn("[OK]", completed.stdout)

    def test_baseline_unrunnable_command_records_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={
                    "1": _command_contract(
                        '["agent-session-loop-not-a-real-binary-xyz"]',
                        expectation="pass",
                    )
                },
            )

            completed = self._run_baseline(plan_dir, repo_root)

            self.assertEqual(1, completed.returncode)
            payload = json.loads(completed.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual("baseline-unsatisfied", payload["reason"])
            check = payload["checks"][0]
            self.assertEqual("error", check["status"])
            self.assertFalse(check["satisfied"])

    def test_baseline_total_budget_clamps_real_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={
                    "1": _command_contract('["sleep", "5"]', expectation="pass")
                },
            )

            completed = self._run_baseline(
                plan_dir, repo_root, extra=("--total-timeout", "0.5")
            )

            # Without the clamp the sleep would run its full 5 seconds,
            # exit 0, and count as satisfied despite blowing the total budget.
            self.assertEqual(1, completed.returncode)
            payload = json.loads(completed.stdout)
            self.assertEqual("baseline-unsatisfied", payload["reason"])
            check = payload["checks"][0]
            self.assertEqual("timeout", check["status"])
            self.assertFalse(check["satisfied"])
            self.assertEqual(0.5, check["budget_seconds"])


if __name__ == "__main__":
    unittest.main()


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load only test cases defined in this focused section."""
    return load_section_tests(loader, __name__)
