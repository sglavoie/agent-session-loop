"""Boundary tests for `agent_session_loop.run_entry`.

The behavioural coverage of this boundary already exists and stays where it is:
`tests/test_asl_supervisor_audit_run_config.py` owns the reconstructed `asl run` command
and the audit flags it recovers, `tests/test_asl_cli.py` and
`tests/test_asl_spark.py` own the resume overlay's effect on individual flags,
`tests/test_asl_run_workspace_guard_exceptions.py` owns the restored workspace binding,
and `tests/test_asl_pause_ux.py`, `tests/test_asl_reply_flows_*.py` and
`tests/test_asl_harness_*.py` drive whole runs through it. None of
them can cheaply state what this module actually owns, which is *the outside of
a run*: the flags it rehydrates and the ordered gate a run passes before a loop
exists. That is what is stated here.

Four contracts, split across sibling shards:

* The extraction contract -- runner-free, no alias left behind, exactly the ten
  symbols the session moved, and the plan's lock as the only thing this
  boundary publishes.
* The delegation contract -- `runner.run_from_args` stays a two-line shim with
  the same name and signature, because `cli.py` reaches it through the string
  `handler_ref="runner:run_from_args"` and `plan_launch.py`, `maintenance.py`
  and `skills/asl/scripts/asl_autopilot.py` call it by name. The shim's whole job is
  to supply the one collaborator this module may not import.
* The seam contract -- `run_locked` is required and keyword-only, and
  `run_loop.run_locked` satisfies the `LockedRun` shape. It is required rather
  than defaulted because it is called only once the plan's lock is held, and a
  default would let a caller start a run this module cannot finish.
* The admission contract -- the ordered gate: a refusal before the lock never
  reaches the locked run, contention is checked only under our own published
  claim, and the lock is released whatever the locked run does. It lives in
  `tests/test_asl_run_entry_admission.py`, and the resume overlay in
  `tests/test_asl_run_entry_resume.py`.

Every run is driven for real against a plan on disk with a fake locked
run. Nothing reaches Git or a harness, so nothing spawns a process, which is
what keeps these modules in `PORTABLE_MODULES`;
`test_driving_the_entry_point_spawns_no_process` asserts that rather than
assuming it.
"""

from __future__ import annotations

import ast
import inspect
import unittest
from pathlib import Path

from agent_session_loop import (
    cli,
    run_entry,
    run_entry_admission,
    run_entry_resume,
    run_entry_resume_command,
    run_loop,
    runner,
    state,
)
from tests.support import assert_no_runner_import, called_names
from tests.support_asl_run_entry import EntryFixture
from tests.support_base import parse_cli_args as _parse

ASL_TEST_PORTABLE = True

#: The symbols this module took from the runner. The program's no-alias rule
#: says the runner keeps none of them behind, so a re-export added later to
#: rescue a stale patch target fails here rather than in review. `run_from_args`
#: is deliberately absent: its *body* moved, its name did not.
MOVED_SYMBOLS = (
    (run_entry_resume, "_RESUME_OVERLAY_EXCLUDED_DESTS"),
    (run_entry_resume, "_resume_overlay_dests"),
    (run_entry_resume, "_RESUME_OVERLAY_DESTS"),
    (run_entry_resume, "_ResumeUnavailable"),
    (run_entry_resume, "_resume_run_tokens"),
    (run_entry_resume, "_explicit_resume_dests"),
    (run_entry_resume_command, "_reconstruct_resume_command"),
    (run_entry_resume_command, "_reconstructed_audit_flags"),
    (run_entry_resume, "_load_resume_state"),
    (run_entry_resume, "_apply_resume_config"),
)

#: Every call that would outlive the process. This boundary publishes exactly
#: one thing -- the plan's run lock -- and `state.acquire_lock` is pinned
#: separately below, so everything else is a flat prohibition: the run state,
#: the events and the turn records all belong to the locked run.
DURABLE_WRITE_NAMES = frozenset(
    {
        "append_event",
        "append_progress_entry",
        "mkdir",
        "rename",
        "rmdir",
        "touch",
        "unlink",
        "utime",
        "write_bytes",
        "write_json_file",
        "write_state",
        "write_text",
    }
)


class ExtractionContractTests(unittest.TestCase):
    """The module is runner-free, aliased nowhere, and publishes only the lock."""

    def test_the_module_never_imports_the_runner(self) -> None:
        for module in (
            run_entry,
            run_entry_admission,
            run_entry_resume,
            run_entry_resume_command,
        ):
            with self.subTest(module=module.__name__):
                assert_no_runner_import(self, module)

    def test_every_moved_symbol_lives_here_and_nowhere_in_the_runner(self) -> None:
        for module, name in MOVED_SYMBOLS:
            with self.subTest(name=name):
                self.assertTrue(hasattr(module, name))
                self.assertFalse(hasattr(runner, name))

    def test_the_boundary_writes_nothing_durable_of_its_own(self) -> None:
        for module in (
            run_entry,
            run_entry_admission,
            run_entry_resume,
            run_entry_resume_command,
        ):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            for node in tree.body:
                if not isinstance(node, ast.FunctionDef | ast.ClassDef):
                    continue
                with self.subTest(module=module.__name__, symbol=node.name):
                    self.assertEqual(
                        frozenset(), called_names(node) & DURABLE_WRITE_NAMES
                    )

    def test_the_lock_is_taken_once_and_always_released(self) -> None:
        source = inspect.getsource(run_entry.run_from_args)
        tree = ast.parse(inspect.cleandoc(source))
        called = [
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"acquire_lock", "release_lock"}
        ]
        self.assertEqual(["acquire_lock", "release_lock"], called)
        # The release must sit in a `finally`, not on the happy path: the
        # locked run raising anything at all still has to give the lock back.
        finallys = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Try) and node.finalbody
        ]
        released_in_finally = any(
            "release_lock" in called_names(statement)
            for node in finallys
            for statement in node.finalbody
        )
        self.assertTrue(released_in_finally)


class DelegationContractTests(unittest.TestCase):
    """`runner.run_from_args` stays the package's public entry, unchanged."""

    def test_the_cli_still_reaches_the_entry_point_through_the_runner(self) -> None:
        args = _parse(["run", "plan-dir"])
        self.assertEqual("runner:run_from_args", args.handler_ref)
        self.assertIs(runner.run_from_args, cli.resolve_handler(args))

    def test_the_public_signature_is_unchanged_by_the_move(self) -> None:
        signature = inspect.signature(runner.run_from_args)
        self.assertEqual(["args", "run_argv"], list(signature.parameters))
        self.assertIs(
            inspect.Parameter.KEYWORD_ONLY, signature.parameters["run_argv"].kind
        )
        self.assertIsNone(signature.parameters["run_argv"].default)
        # The seam is the shim's business, not the caller's.
        self.assertNotIn("run_locked", signature.parameters)

    def test_the_shim_is_one_delegation_that_supplies_the_seam(self) -> None:
        tree = ast.parse(inspect.cleandoc(inspect.getsource(runner.run_from_args)))
        body = [
            node
            for node in tree.body[0].body  # type: ignore[attr-defined]
            if not isinstance(node, ast.Expr)  # the docstring
        ]
        self.assertEqual(1, len(body))
        returned = body[0]
        self.assertIsInstance(returned, ast.Return)
        call = returned.value  # type: ignore[union-attr]
        self.assertIsInstance(call, ast.Call)
        self.assertEqual("run_from_args", call.func.attr)  # type: ignore[union-attr]
        self.assertEqual("run_entry", call.func.value.id)  # type: ignore[union-attr]
        seam = {keyword.arg: keyword.value for keyword in call.keywords}  # type: ignore[union-attr]
        self.assertEqual({"run_argv", "run_locked"}, set(seam))
        self.assertEqual("run_loop.run_locked", ast.unparse(seam["run_locked"]))


class LockedRunSeamTests(unittest.TestCase):
    """The one collaborator this module may not import enters as a Protocol."""

    def test_the_seam_is_required_and_keyword_only(self) -> None:
        parameter = inspect.signature(run_entry.run_from_args).parameters["run_locked"]
        self.assertIs(inspect.Parameter.KEYWORD_ONLY, parameter.kind)
        self.assertIs(inspect.Parameter.empty, parameter.default)

    def test_the_runners_locked_run_satisfies_the_declared_shape(self) -> None:
        declared = inspect.signature(run_entry.LockedRun.__call__).parameters
        actual = inspect.signature(run_loop.run_locked).parameters
        expected = {name for name in declared if name != "self"}
        self.assertTrue(expected)
        for name in expected:
            with self.subTest(parameter=name):
                self.assertIn(name, actual)
                self.assertIs(inspect.Parameter.KEYWORD_ONLY, actual[name].kind)
        # Every argument the runner's locked run requires must be one the seam
        # promises to pass, or the entry point cannot call it.
        required = {
            name
            for name, parameter in actual.items()
            if parameter.default is inspect.Parameter.empty
        }
        self.assertTrue(required <= expected)

    def test_the_entry_point_hands_the_seam_the_resolved_run(self) -> None:
        fixture = EntryFixture(self, ("pending",))
        code, _payload = fixture.run()
        self.assertEqual(0, code)
        self.assertEqual(1, len(fixture.calls))
        call = fixture.calls[0]
        self.assertIsInstance(call["lock_info"], state.LockInfo)
        self.assertTrue(call["run_id"])
        # The loop is handed the *resolved* root, not the raw `--cwd`: root and
        # workspace resolution happen on this side of the lock.
        self.assertIsNotNone(call["verification_context"])
        self.assertEqual(call["verification_context"].root, call["cwd"])


if __name__ == "__main__":
    unittest.main()
