"""Boundary tests for `agent_session_loop.run_outcome`.

The behavioural coverage of the outcome printer already exists and stays where
it is: `tests/test_asl_pause_ux.py` owns the paused text output and the
questions hint, `tests/test_asl_cli.py` owns the `--dry-run` preview lines, and
`tests/test_asl_control_signal.py` drives a real run through `_emit_run_payload`
while the lock is held open. None of them can cheaply state what this module actually
owns, which is *the last thing a run says on the one path where nothing else
can be said*, so that is what is stated here.

Four contracts:

* The extraction contract -- runner-free, no alias left behind, exactly the
  eight symbols the session moved, and no durable write anywhere.
* The reader contract -- every `payload[...]` key the printer indexes without a
  presence check is supplied by both payloads that reach it: the one
  `run_payloads._initial_payload` seeds and the one `_error_payload` builds
  here. Session 25's handoff nominated this as the pin for those reads; the key
  list is derived from the source by AST rather than curated, so a new bare
  index that nothing seeds fails here instead of raising `KeyError` mid-run.
* The stderr contract -- `_print_text_outcome` is the only function here that
  resolves `sys.stderr`, and it is allowed to only because it runs after the
  run has ended, when `run_reporting`'s coordinator no longer exists to race.
  `tests/test_asl_run_reporting.py` states the other half of that rule.
* The terminal-emission contract -- a dead pipe never kills the run, because
  a run that reached its loop has already written its terminal record to
  `state.json` (best-effort on a crash), and a refusal before the lock has no
  run record to lose.

Every payload here is built for real against a plan on disk. Nothing reaches
Git or a harness, so nothing spawns a process, which is what keeps this module
in `PORTABLE_MODULES`; `test_printing_every_outcome_spawns_no_process` asserts
that rather than assuming it.
"""

from __future__ import annotations

from tests.asl_run_outcome_support import (
    DURABLE_WRITE_NAMES,
    INDEXED_ALWAYS,
    INDEXED_ON_FAILURE,
    INDEXED_ON_SUCCESS,
    INDEXED_UNDER_GUARD,
    MOVED_FUNCTIONS,
    Path,
    _bare_payload_reads,
    _PlanFixture,
    _stderr_owners,
    assert_no_runner_import,
    ast,
    called_names,
    events,
    io,
    mock,
    plans_files,
    redirect_stderr,
    redirect_stdout,
    run_outcome,
    runner,
    state,
    unittest,
)

ASL_TEST_PORTABLE = True


class RunOutcomeBoundaryTests(unittest.TestCase):
    """The module is runner-free, aliased nowhere, and writes nothing."""

    def setUp(self) -> None:
        self.source = Path(run_outcome.__file__ or "").read_text(encoding="utf-8")
        self.tree = ast.parse(self.source)

    def test_the_module_does_not_import_the_runner(self) -> None:
        assert_no_runner_import(self, run_outcome)

    def test_the_runner_keeps_no_alias_for_the_moved_symbols(self) -> None:
        for name in MOVED_FUNCTIONS:
            with self.subTest(name=name):
                self.assertFalse(hasattr(runner, name))
                self.assertTrue(hasattr(run_outcome, name))

    def test_the_module_owns_exactly_the_symbols_the_session_moved(self) -> None:
        functions = {
            node.name
            for node in self.tree.body
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        }
        classes = {
            node.name for node in self.tree.body if isinstance(node, ast.ClassDef)
        }
        constants = {
            target.id
            for node in self.tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        self.assertEqual(set(MOVED_FUNCTIONS), functions)
        self.assertEqual(set(), classes)
        self.assertEqual(set(), constants)

    def test_this_boundary_makes_no_durable_write(self) -> None:
        # The run's durable record is written before this module is reached.
        # A printer that learned to persist its own output would be writing
        # after the run released its mutex.
        self.assertEqual(frozenset(), called_names(self.tree) & DURABLE_WRITE_NAMES)


class StderrOwnershipTests(unittest.TestCase):
    """One writer here, and it runs where no coordinator exists to race."""

    def test_only_the_text_printer_resolves_sys_stderr(self) -> None:
        source = Path(run_outcome.__file__ or "").read_text(encoding="utf-8")
        self.assertEqual({"_print_text_outcome"}, _stderr_owners(source))

    def test_the_failure_half_goes_to_stderr_and_the_result_half_to_stdout(
        self,
    ) -> None:
        plan = _PlanFixture(self, ("pending",))
        payload = plan.error(reason="invalid-input", message="bad flag")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            run_outcome._print_text_outcome(payload)

        self.assertIn("Run failed: invalid-input", err.getvalue())
        # The reason alone does not say what to fix; the message does.
        self.assertIn("Error: bad flag", err.getvalue())
        self.assertNotIn("Run failed", out.getvalue())
        self.assertIn(f"Plan: {payload['plan_dir']}", out.getvalue())

    def test_the_spark_line_labels_its_availability(self) -> None:
        # `asl status` labels the reason `availability`; the run summary used
        # to print it bare (`route none; disabled`).
        plan = _PlanFixture(self, ("pending",))
        payload = plan.seeded()
        payload["spark"] = {"enabled": False, "reason": "disabled"}
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_outcome._print_text_outcome(payload)

        self.assertIn(
            "Spark: disabled; route none; availability disabled", out.getvalue()
        )


class ReaderContractTests(unittest.TestCase):
    """Every key the printer indexes bare is a key its two payloads supply."""

    def setUp(self) -> None:
        source = Path(run_outcome.__file__ or "").read_text(encoding="utf-8")
        self.reads = _bare_payload_reads(ast.parse(source))
        self.plan = _PlanFixture(self, ("pending", "pending"))

    def test_the_key_tables_below_cover_every_bare_read(self) -> None:
        # Derived from the source, so a new `payload["x"]` added to the printer
        # lands in no table and fails here rather than in a live run.
        self.assertEqual(
            INDEXED_ALWAYS
            | INDEXED_ON_FAILURE
            | INDEXED_ON_SUCCESS
            | INDEXED_UNDER_GUARD,
            self.reads,
        )

    def test_the_seeded_payload_supplies_every_key_the_printer_indexes(self) -> None:
        # The cross-boundary half of session 25's contract: `run_payloads`
        # seeds the shape, this module reads it without a presence check, and
        # nothing between them checks that the two agree. This does.
        payload = self.plan.seeded()
        for key in INDEXED_ALWAYS | INDEXED_ON_FAILURE | INDEXED_ON_SUCCESS:
            with self.subTest(key=key):
                self.assertIn(key, payload)

    def test_the_error_payload_supplies_every_key_the_failure_path_reads(
        self,
    ) -> None:
        # `_error_payload` never reports `ok`, so the success-only keys are
        # legitimately absent; everything the failed and paused branches touch
        # is not.
        for paused in (False, True):
            payload = self.plan.error(paused=paused)
            self.assertFalse(payload["ok"])
            for key in INDEXED_ALWAYS | INDEXED_ON_FAILURE:
                with self.subTest(paused=paused, key=key):
                    self.assertIn(key, payload)

    def test_both_payloads_print_without_a_key_error(self) -> None:
        # The tables above say the keys are present; this says the printer
        # actually gets through both documents end to end.
        for label, payload in (
            ("seeded", self.plan.seeded()),
            ("failed", self.plan.error()),
            ("paused", self.plan.error(reason="runner-pause", paused=True)),
        ):
            with (
                self.subTest(payload=label),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                run_outcome._print_text_outcome(payload)


class ErrorPayloadTests(unittest.TestCase):
    """The payload of last resort, and the classifier in front of it."""

    def setUp(self) -> None:
        self.plan = _PlanFixture(self, ("pending", "pending"))

    def test_lock_contention_is_a_pause_and_anything_else_is_a_failure(self) -> None:
        for message, expected in (
            ("plan is locked by pid 4 on some-other-host", ("lock-contention", True)),
            ("could not acquire lock", ("lock-contention", True)),
            ("state.json is unreadable", ("state-error", False)),
        ):
            with self.subTest(message=message):
                self.assertEqual(
                    expected,
                    run_outcome._state_error_reason(state.StateError(message)),
                )

    def test_a_paused_error_payload_carries_the_pause_classification(self) -> None:
        # `run_termination.set_pause` attaches the same single-source-of-truth
        # block, so a run that paused before it ever started is classified the
        # same way as one that paused mid-loop.
        paused = self.plan.error(reason="lock-contention", paused=True)
        self.assertTrue(paused["paused"])
        self.assertEqual("lock-contention", paused["pause_reason"])
        self.assertIsInstance(paused["pause_policy"], dict)

        failed = self.plan.error(reason="invalid-input")
        self.assertNotIn("pause_policy", failed)

    def test_a_snapshot_adds_the_state_paths_and_both_snapshot_blocks(self) -> None:
        without = self.plan.error()
        self.assertNotIn("state_path", without)
        self.assertNotIn("final_snapshot", without)

        with_snapshot = self.plan.error(snapshot=self.plan.snapshot())
        self.assertEqual(str(self.plan.plan_state), with_snapshot["state_dir"])
        self.assertEqual(
            str(self.plan.plan_state / events.EVENTS_FILE_NAME),
            with_snapshot["event_path"],
        )
        self.assertEqual(with_snapshot["event_path"], with_snapshot["events_path"])
        self.assertEqual(
            with_snapshot["initial_snapshot"], with_snapshot["final_snapshot"]
        )

    def test_a_review_run_names_the_output_path_and_the_skip_reason(self) -> None:
        plain = self.plan.error(reason="invalid-input")
        self.assertFalse(plain["review_requested"])
        self.assertIsNone(plain["review_output_path"])
        self.assertIsNone(plain["review_skipped_reason"])

        review = self.plan.error("--review-harness", "claude", reason="invalid-input")
        self.assertTrue(review["review_requested"])
        self.assertTrue(review["review_output_path"])
        self.assertEqual("invalid-input", review["review_skipped_reason"])

    def test_an_uncanonicalizable_plan_dir_degrades_to_the_raw_argument(self) -> None:
        args = self.plan.args()
        with mock.patch.object(
            plans_files, "canonicalize_path", side_effect=OSError("no")
        ):
            payload = run_outcome._error_payload(
                args, reason="invalid-input", message="boom", paused=False
            )
        self.assertEqual(str(args.plan_dir), payload["plan_dir"])
