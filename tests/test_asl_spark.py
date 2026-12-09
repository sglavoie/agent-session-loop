"""Selective Spark routing, cooldown, and compatibility tests."""

from __future__ import annotations

import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    cli,
    config,
    prepare_commands,
    prepare_expansion,
    prepare_parsing,
    prepare_validation_store,
    review_guard,
    run_entry_resume,
    run_flags,
    run_inputs,
    run_selection,
    runner,
    state,
)
from tests.support import (
    _validator_payload,
    _write_prepare_plan,
)

ASL_TEST_LANE = "integration"


class SparkFlagTests(unittest.TestCase):
    def test_run_flags_are_opt_in_and_no_spark_overrides(self) -> None:
        parser = cli.build_parser()
        self.assertFalse(parser.parse_args(["run", "/tmp/plan"]).spark)
        self.assertTrue(parser.parse_args(["run", "/tmp/plan", "--spark"]).spark)
        self.assertFalse(parser.parse_args(["run", "/tmp/plan", "--no-spark"]).spark)

    def test_non_codex_spark_is_rejected_by_shared_validation(self) -> None:
        namespace = argparse.Namespace(
            harness="claude",
            spark=True,
            review_harness=None,
            review_harness_model=None,
            audit_harness=None,
        )
        errors = run_flags.validate_run_namespace(namespace)
        self.assertIn("requires the initial --harness", errors[0].message)

    def test_prepare_commands_forward_spark(self) -> None:
        command = prepare_commands._format_run_command(
            Path("/tmp/plan"),
            cwd=Path("/tmp/repo"),
            harness_name="codex",
            harness_model="gpt-baseline",
            spark=True,
            review_harness=None,
            review_harness_model=None,
        )
        self.assertIn("--spark", command.split())

    def test_resume_restores_spark_and_explicit_no_spark_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan_dir = root / "plan"
            plan_dir.mkdir()
            plan_state = state.plan_state_dir(plan_dir, root / "state")
            plan_state.mkdir(parents=True)
            (plan_state / "state.json").write_text(
                json.dumps({"run_config": {"spark": True}}), encoding="utf-8"
            )
            parser = cli.build_parser()

            restored = parser.parse_args(
                ["run", str(plan_dir), "--state-dir", str(root / "state"), "--resume"]
            )
            run_entry_resume._apply_resume_config(
                restored,
                ["run", str(plan_dir), "--state-dir", str(root / "state"), "--resume"],
            )
            self.assertTrue(restored.spark)

            disabled_argv = [
                "run",
                str(plan_dir),
                "--state-dir",
                str(root / "state"),
                "--resume",
                "--no-spark",
            ]
            disabled = parser.parse_args(disabled_argv)
            run_entry_resume._apply_resume_config(disabled, disabled_argv)
            self.assertFalse(disabled.spark)

    def test_spark_requires_resolved_distinct_baseline(self) -> None:
        parser = cli.build_parser()
        with tempfile.TemporaryDirectory() as tmp:
            unresolved = parser.parse_args(
                ["run", "/tmp/plan", "--cwd", tmp, "--spark"]
            )
            with (
                mock.patch.object(
                    config,
                    "native_model_payload",
                    return_value={
                        "model": config.NATIVE_MODEL_DEFAULT,
                        "model_source": config.MODEL_SOURCE_UNRESOLVED,
                    },
                ),
                self.assertRaisesRegex(runner.RunError, "resolved baseline"),
            ):
                run_inputs._validate_run_inputs(
                    unresolved,
                    resolve_review_guard_excludes=review_guard._review_guard_excludes,
                )

            same_model = parser.parse_args(
                [
                    "run",
                    "/tmp/plan",
                    "--cwd",
                    tmp,
                    "--spark",
                    "--harness-model",
                    run_selection.SPARK_MODEL,
                ]
            )
            with self.assertRaisesRegex(runner.RunError, "must differ"):
                run_inputs._validate_run_inputs(
                    same_model,
                    resolve_review_guard_excludes=review_guard._review_guard_excludes,
                )


class SparkSuitabilityTests(unittest.TestCase):
    def test_valid_marker_round_trips_and_renders(self) -> None:
        payload = _validator_payload()
        payload["sessions"][0]["spark"] = {
            "eligible": True,
            "reason": "small explicit change with a settled contract",
        }
        validation = prepare_parsing.parse_validator_output(payload)
        session = validation.sessions[0]
        self.assertTrue(session.spark.eligible)
        self.assertEqual(
            validation,
            prepare_parsing.parse_validator_output(validation.to_dict()),
        )
        self.assertIn(
            "**Spark eligible**: yes",
            prepare_expansion.render_expansion(session, codebase_root="/repo"),
        )

    def test_missing_and_malformed_markers_use_baseline(self) -> None:
        missing = prepare_parsing.parse_validator_output(_validator_payload()).sessions[
            0
        ]
        self.assertFalse(missing.spark.eligible)
        self.assertIn("missing", missing.spark.reason)

        malformed_payload = _validator_payload()
        malformed_payload["sessions"][0]["spark"] = {"eligible": "yes"}
        malformed = prepare_parsing.parse_validator_output(malformed_payload).sessions[
            0
        ]
        self.assertFalse(malformed.spark.eligible)
        self.assertIn("malformed", malformed.spark.reason)


class SparkExpandIngestTests(unittest.TestCase):
    def _ingest(self, plan_dir: Path, batch: Path) -> dict:
        args = cli.build_parser().parse_args(
            ["expand-ingest", str(plan_dir), "--batch-file", str(batch), "--json"]
        )
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = cli.resolve_handler(args)(args)
        self.assertEqual(0, code)
        return json.loads(stdout.getvalue())

    def test_marker_reaches_the_stored_aggregate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            plan_dir = tmp_path / "plan"
            _write_prepare_plan(plan_dir, ("1",))
            payload = _validator_payload(
                spark={"eligible": True, "reason": "single-file change, settled scope"}
            )
            batch = tmp_path / "batch.json"
            batch.write_text(json.dumps(payload), encoding="utf-8")

            body = self._ingest(plan_dir, batch)

            self.assertEqual([], body["spark_missing"])
            stored = prepare_validation_store.load_prepare_validation(plan_dir)
            assert stored is not None
            session = stored.session("1")
            assert session is not None
            self.assertTrue(session.spark.eligible)

    def test_dropped_marker_is_reported_per_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            plan_dir = tmp_path / "plan"
            _write_prepare_plan(plan_dir, ("1",))
            batch = tmp_path / "batch.json"
            batch.write_text(json.dumps(_validator_payload()), encoding="utf-8")

            body = self._ingest(plan_dir, batch)

            self.assertEqual(["1"], body["spark_missing"])


class SparkRoutingTests(unittest.TestCase):
    @staticmethod
    def _args(**overrides: object) -> argparse.Namespace:
        values = {
            "harness": "codex",
            "harness_model": "gpt-baseline",
            "review_harness_model": None,
            "effort": "high",
            "spark": True,
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    @mock.patch.object(
        run_selection,
        "_session_spark_suitability",
        return_value=(True, "small explicit session"),
    )
    def test_eligible_codex_routes_spark(self, _suitability: mock.Mock) -> None:
        model, selected, route = run_selection._spark_turn_route(
            self._args(),
            plan_dir=Path("/tmp/plan"),
            session_path=Path("/tmp/plan/session-1.md"),
            session_id="1",
            harness="codex",
            is_review_turn=False,
            implementation_overrides={},
            spark_state={"available": True},
            run_suppression=None,
        )
        self.assertEqual(run_selection.SPARK_MODEL, model)
        self.assertEqual(config.MODEL_SOURCE_SPARK, selected["model_source"])
        self.assertEqual("spark", route["decision"])
        self.assertEqual("high", selected["effort"])

    @mock.patch.object(
        run_selection,
        "_session_spark_suitability",
        return_value=(True, "small explicit session"),
    )
    def test_override_and_cooldown_route_baseline(
        self, _suitability: mock.Mock
    ) -> None:
        for overrides, availability_state, suppression, cause in (
            (
                {"codex": {"model": "gpt-live"}},
                {"available": True},
                None,
                "live-set-model-override",
            ),
            (
                {},
                {"available": False, "reason": "quota-exhausted"},
                None,
                "quota-exhausted",
            ),
            (
                {},
                {"available": True},
                "quota-exhausted-for-current-run",
                "quota-exhausted-for-current-run",
            ),
        ):
            with self.subTest(cause=cause):
                model, _selected, route = run_selection._spark_turn_route(
                    self._args(),
                    plan_dir=Path("/tmp/plan"),
                    session_path=Path("/tmp/plan/session-1.md"),
                    session_id="1",
                    harness="codex",
                    is_review_turn=False,
                    implementation_overrides=overrides,
                    spark_state=availability_state,
                    run_suppression=suppression,
                )
                self.assertNotEqual(run_selection.SPARK_MODEL, model)
                self.assertEqual("baseline", route["decision"])
                self.assertEqual(cause, route["suppression_cause"])
