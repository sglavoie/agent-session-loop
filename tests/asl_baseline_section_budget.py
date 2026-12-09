# mypy: disable-error-code="name-defined,attr-defined,no-redef"
# ruff: noqa: E402, F403, F405, I001
from . import test_asl_baseline_shared as _shared

globals().update(
    {name: value for name, value in vars(_shared).items() if not name.startswith("__")}
)
from .test_asl_baseline_shared import *
from .support_base import load_section_tests
from .asl_baseline_section_contract import *


class BaselineTotalBudgetTests(unittest.TestCase):
    """The total baseline budget is a fail-closed gate, not advisory (M2)."""

    def _pass_result(self, check: contracts.VerificationCheck, duration: float):
        return verification_models.CheckResult(
            name=check.name,
            kind="command",
            status="pass",
            detail="command exited 0",
            returncode=0,
            duration_seconds=duration,
        )

    def test_command_timeout_clamped_to_remaining_total_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending", "pending"),
                contracts_by_id={
                    "1": _command_contract('["true"]', session="1"),
                    "2": _command_contract('["echo", "x"]', session="2", name="cmd2"),
                },
            )
            seen_timeouts: list[float] = []

            def fake_run_check(check, *, repo_root):
                seen_timeouts.append(check.timeout_seconds)
                return self._pass_result(check, 4.0)

            with mock.patch.object(baseline_run, "run_check", fake_run_check):
                result = baseline.run_baseline(plan_dir, repo_root, total_timeout=10.0)

            # First check gets the full remaining budget (10s), the second
            # only what the first left over (10 - 4 = 6s), not its own 120s
            # per-check budget.
            self.assertEqual([10.0, 6.0], seen_timeouts)
            self.assertFalse(result.total_exceeded)
            self.assertTrue(result.all_satisfied)

    def test_a_check_two_sessions_share_is_budgeted_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending", "pending"),
                contracts_by_id={
                    "1": _command_contract('["true"]', session="1"),
                    "2": _command_contract('["true"]', session="2"),
                },
            )
            seen_timeouts: list[float] = []

            def fake_run_check(check, *, repo_root):
                seen_timeouts.append(check.timeout_seconds)
                return self._pass_result(check, 1.0)

            with mock.patch.object(baseline_run, "run_check", fake_run_check):
                result = baseline.run_baseline(plan_dir, repo_root)

            # One execution, so the total is that one check's budget, not two.
            self.assertEqual(1, len(seen_timeouts))
            self.assertEqual(seen_timeouts[0], result.total_budget_seconds)

    def test_success_after_total_budget_overrun_is_unsatisfied(self) -> None:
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

            def fake_run_check(check, *, repo_root):
                return self._pass_result(check, 6.0)

            with mock.patch.object(baseline_run, "run_check", fake_run_check):
                result = baseline.run_baseline(plan_dir, repo_root, total_timeout=5.0)

            outcome = result.outcomes[0]
            self.assertEqual("pass", outcome.status)
            self.assertFalse(outcome.satisfied)
            self.assertTrue(outcome.total_budget_exceeded)
            self.assertIn("total baseline budget", outcome.detail)
            self.assertTrue(result.total_exceeded)
            self.assertFalse(result.all_satisfied)
            cache = baseline_cache.BaselineCache.load(result.results_path)
            record = cache.get(outcome.key)
            assert record is not None
            self.assertFalse(record.result["satisfied"])
            self.assertTrue(record.result["total_budget_exceeded"])

    def test_skipped_check_after_budget_exhaustion_marks_overrun(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("pending", "pending"),
                contracts_by_id={
                    "1": _command_contract('["true"]', session="1"),
                    "2": _command_contract('["echo", "x"]', session="2", name="cmd2"),
                },
            )

            def fake_run_check(check, *, repo_root):
                return self._pass_result(check, 5.0)

            with mock.patch.object(baseline_run, "run_check", fake_run_check):
                result = baseline.run_baseline(plan_dir, repo_root, total_timeout=5.0)

            skipped = result.outcomes[1]
            self.assertEqual("skip", skipped.status)
            self.assertFalse(skipped.satisfied)
            self.assertTrue(skipped.total_budget_exceeded)

    def test_session_ids_restrict_the_run_to_those_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(
                plan_dir,
                ("complete", "pending"),
                contracts_by_id={
                    "1": _command_contract('["true"]', session="1"),
                    "2": _command_contract('["echo", "x"]', session="2", name="cmd2"),
                },
            )
            seen: list[str] = []

            def fake_run_check(check, *, repo_root):
                seen.append(check.name)
                return self._pass_result(check, 1.0)

            with mock.patch.object(baseline_run, "run_check", fake_run_check):
                result = baseline.run_baseline(
                    plan_dir, repo_root, session_ids=frozenset({"2"})
                )

            # ASI-6: the completed session's check is never re-judged.
            self.assertEqual(["cmd2"], seen)
            self.assertEqual(["2"], [o.session_id for o in result.outcomes])


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load only test cases defined in this focused section."""
    return load_section_tests(loader, __name__)
