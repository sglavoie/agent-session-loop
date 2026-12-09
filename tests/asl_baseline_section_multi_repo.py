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


class MultiRepositoryBaselineTests(unittest.TestCase):
    def test_non_git_registered_repository_is_unavailable_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace_root = root / "workspace"
            specs = DEFAULT_MULTI_REPO_SPECS[:1]
            repositories = init_multi_repo_workspace(workspace_root, specs)
            plan_dir = root / "plan"
            contract = _contract_block(
                json.dumps(
                    {
                        "type": "file_exists",
                        "path": "README.md",
                        "name": "readme",
                        "repo": "SVC",
                        "baseline_expectation": "pass",
                    }
                )
            )
            write_multi_repo_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={"1": contract},
                specs=specs,
            )
            context = verification_models.verification_context_from_plan(
                plan_dir, workspace_root
            )
            shutil.rmtree(repositories["SVC"] / ".git")

            _digest, available = baseline._registered_repository_fingerprint(
                context, plan_dir
            )
            run = baseline.run_baseline(plan_dir, workspace_root, context=context)

            self.assertFalse(available)
            self.assertFalse(run.all_satisfied)
            self.assertEqual("pass", run.outcomes[0].status)
            self.assertFalse(run.outcomes[0].satisfied)
            self.assertFalse(run.outcomes[0].repository_evidence_available)

    def test_resolves_all_checks_before_executing_baseline_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace_root = root / "workspace"
            specs = DEFAULT_MULTI_REPO_SPECS[:1]
            repositories = init_multi_repo_workspace(workspace_root, specs)
            outside = root / "outside"
            outside.mkdir()
            (outside / "file.txt").write_text("outside\n", encoding="utf-8")
            os.symlink(outside, repositories["SVC"] / "link")
            marker = root / "marker.txt"
            plan_dir = root / "plan"
            command = _contract_block(
                json.dumps(
                    {
                        "type": "command",
                        "argv": [
                            sys.executable,
                            "-c",
                            f"open({str(marker)!r}, 'a').write('x')",
                        ],
                        "name": "side-effect",
                        "repo": "SVC",
                        "baseline_expectation": "pass",
                    }
                ),
                session="1",
            )
            escaping = _contract_block(
                json.dumps(
                    {
                        "type": "file_exists",
                        "path": "link/file.txt",
                        "name": "escapes",
                        "repo": "SVC",
                        "baseline_expectation": "pass",
                    }
                ),
                session="2",
            )
            write_multi_repo_plan(
                plan_dir,
                ("pending", "pending"),
                contracts_by_id={"1": command, "2": escaping},
                specs=specs,
            )

            for _attempt in range(2):
                with self.assertRaisesRegex(
                    plans_errors.PlanError, "escapes repository"
                ):
                    baseline.run_baseline(plan_dir, workspace_root)

            self.assertFalse(marker.exists())
            results_path = plan_dir / baseline_cache.BASELINE_RESULTS_FILENAME
            self.assertTrue(results_path.is_file())
            self.assertEqual(0, len(baseline_cache.BaselineCache.load(results_path)))

    def test_aggregate_refuses_unavailable_repository_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace_root = root / "workspace"
            specs = DEFAULT_MULTI_REPO_SPECS[:1]
            init_multi_repo_workspace(workspace_root, specs)
            plan_dir = root / "plan"
            write_multi_repo_plan(plan_dir, ("pending",), specs=specs)
            context = verification_models.verification_context_from_plan(
                plan_dir, workspace_root
            )

            with mock.patch.object(
                baseline_evidence,
                "_registered_repository_fingerprint",
                return_value=("same-digest", True),
            ):
                self.assertEqual(
                    "same-digest",
                    baseline.aggregate_repository_fingerprint(context, plan_dir),
                )
            with (
                mock.patch.object(
                    baseline_evidence,
                    "_registered_repository_fingerprint",
                    return_value=("same-digest", False),
                ),
                self.assertRaisesRegex(plans_errors.PlanError, "unavailable"),
            ):
                baseline.aggregate_repository_fingerprint(context, plan_dir)

    def test_records_registry_aggregate_and_invalidates_on_other_repo_change(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace_root = root / "workspace"
            specs = DEFAULT_MULTI_REPO_SPECS[:2]
            repositories = init_multi_repo_workspace(workspace_root, specs)
            (repositories["SVC"] / "baseline.txt").write_text(
                "present\n", encoding="utf-8"
            )
            plan_dir = root / "plan"
            contract = _contract_block(
                '{"type": "file_exists", "path": "baseline.txt", '
                '"name": "baseline", "repo": "SVC", '
                '"baseline_expectation": "pass"}'
            )
            write_multi_repo_plan(
                plan_dir,
                ("pending",),
                contracts_by_id={"1": contract},
                specs=specs,
            )

            run = baseline.run_baseline(plan_dir, workspace_root)

            self.assertTrue(run.all_satisfied)
            outcome = run.outcomes[0]
            self.assertEqual("SVC", outcome.repo)
            self.assertEqual("SVC:baseline.txt", outcome.qualified_path)
            self.assertEqual(run.registry_digest, outcome.registry_digest)
            self.assertEqual(
                run.aggregate_repository_fingerprint,
                outcome.aggregate_repository_fingerprint,
            )
            cache = baseline_cache.BaselineCache.load(run.results_path)
            record = cache.get(outcome.key)
            assert record is not None
            context = verification_models.verification_context_from_plan(
                plan_dir, workspace_root
            )
            self.assertTrue(
                baseline.baseline_evidence_is_current(record.result, context, plan_dir)
            )

            (repositories["OAK"] / "untracked.txt").write_text(
                "changed\n", encoding="utf-8"
            )

            self.assertFalse(
                baseline.baseline_evidence_is_current(record.result, context, plan_dir)
            )


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load only test cases defined in this focused section."""
    return load_section_tests(loader, __name__)
