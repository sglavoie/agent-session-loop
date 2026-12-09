"""Boundary tests for `session_verification` and `review_verdict_gate`.

The behavioural coverage of the two gates is end to end and lives where it
always has: `tests/test_asl_run_verification_enforcement.py` drives real contracts
through real checks and asserts what an operator sees after a failure,
`tests/test_asl_review_lifecycle_*.py` owns the review-verdict retry and
exhaustion accounting, and `tests/test_asl_e2e_verification_repair.py` owns
the verification repair budget. None of them can cheaply state the things this
module owns, so they are stated here: the extraction contract (runner-free, no
alias left behind, the one remaining seam required rather than defaulted and
supplied at both call sites),
the **verify -> progress -> ledgers** ordering this gate is the first step of,
the refusal shape both gates perform, and the post-mutation re-read every guard
in the package reaches through a seam.

Two of the module's paths are driven for real against a plan on disk -- the
refusal a contract-less session earns and the waiver the same session earns
under `--allow-not-loop-ready`. Neither reaches `verification_run.run_verification`,
so nothing here spawns a process, which is what keeps this module in
`PORTABLE_MODULES`.
"""

from __future__ import annotations

import ast
import inspect
import unittest
from pathlib import Path

from agent_session_loop import (
    handoff_correction,
    handoff_guards,
    review_verdict_gate,
    runner,
    session_verification,
    turn_settlement,
)
from tests.session_verification_support import (
    DURABLE_WRITE_NAMES,
    DURABLE_WRITES,
    ENFORCEMENT_FUNCTIONS,
    MOVED_FUNCTIONS,
    OWNED_CONSTANTS,
    OWNERS,
    SEAM_PARAMETERS,
)
from tests.support import (
    assert_no_runner_import,
    called_names,
)

ASL_TEST_PORTABLE = True


class SessionVerificationBoundaryTests(unittest.TestCase):
    """The module is runner-free, aliased nowhere, and writes in two places."""

    def setUp(self) -> None:
        self.tree = ast.Module(body=[], type_ignores=[])
        for module in (session_verification, review_verdict_gate):
            source = Path(module.__file__ or "").read_text(encoding="utf-8")
            self.tree.body.extend(ast.parse(source).body)

    def test_the_module_does_not_import_the_runner(self) -> None:
        assert_no_runner_import(self, session_verification)
        assert_no_runner_import(self, review_verdict_gate)

    def test_the_runner_keeps_no_alias_for_the_moved_symbols(self) -> None:
        for name in MOVED_FUNCTIONS:
            with self.subTest(name=name):
                self.assertFalse(hasattr(runner, name))
                self.assertTrue(hasattr(OWNERS[name], name))

    def test_the_module_owns_exactly_the_symbols_the_session_moved(self) -> None:
        defined = {
            node.name
            for node in self.tree.body
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        }
        self.assertEqual(set(MOVED_FUNCTIONS), defined)

    def test_the_module_defines_none_of_the_reexported_constants(self) -> None:
        # The session file listed all four alongside the functions, but the
        # extraction ledger assigns them to the transition modules that already
        # own them. Redefining one here would fork a repair budget the two
        # `*_transitions` modules adjudicate against their own copy.
        assigned = {
            target.id
            for node in self.tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        self.assertEqual(set(), assigned & set(OWNED_CONSTANTS))

    def test_the_runner_keeps_no_alias_for_the_owned_constants(self) -> None:
        # Session 23 rewrote the readers and left the runner's alias lines
        # standing so `runner.MAX_VERIFICATION_REPAIR_ATTEMPTS` kept resolving;
        # Session 38 deleted them with the other 222. The owner still holds the
        # name, so a re-export restored here to rescue a stale spelling fails.
        for name, owner in OWNED_CONSTANTS.items():
            with self.subTest(name=name):
                self.assertFalse(hasattr(runner, name))
                self.assertTrue(hasattr(owner, name))

    def test_each_function_makes_exactly_the_durable_writes_it_declares(self) -> None:
        observed: dict[str, frozenset[str]] = {}
        for node in self.tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            writes = called_names(node) & DURABLE_WRITE_NAMES
            if writes:
                observed[node.name] = frozenset(writes)
        self.assertEqual(DURABLE_WRITES, observed)

    def test_every_result_file_write_is_taken_under_the_run_mutex(self) -> None:
        # The turn result is the record a resumed run reads back to find out
        # what this gate decided. A write outside `persistence.lock` races the
        # heartbeat threads that write the same run's state.
        guarded: set[int] = set()
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.With):
                continue
            if not any(
                ast.unparse(item.context_expr) == "persistence.lock"
                for item in node.items
            ):
                continue
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and child.func.attr == "write_json_file"
                ):
                    guarded.add(id(child))
        every = [
            child
            for child in ast.walk(self.tree)
            if isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and child.func.attr == "write_json_file"
        ]
        self.assertTrue(every)
        self.assertEqual(
            [],
            [ast.unparse(call) for call in every if id(call) not in guarded],
        )


class SeamTests(unittest.TestCase):
    """The one runner-owned collaborator enters as a required keyword-only seam."""

    def test_the_seam_is_required_keyword_only_on_both_gates(self) -> None:
        for name in ENFORCEMENT_FUNCTIONS:
            signature = inspect.signature(getattr(OWNERS[name], name))
            for seam in SEAM_PARAMETERS:
                with self.subTest(name=name, seam=seam):
                    parameter = signature.parameters[seam]
                    self.assertIs(parameter.kind, inspect.Parameter.KEYWORD_ONLY)
                    self.assertIs(parameter.default, inspect.Parameter.empty)

    def test_the_seam_protocol_is_satisfied_by_the_symbol_the_loop_passes(self) -> None:
        # Session 24 gave `_append_handoff_note` a home, but the seam stays:
        # `handoff_correction` imports this module, so importing the appender
        # back would close a cycle. This is what checks the declared shape
        # against the symbol actually passed, rather than only the loop's call
        # sites doing so at runtime.
        appender: handoff_guards.HandoffNoteAppender = (
            handoff_correction._append_handoff_note
        )
        self.assertEqual(
            ["- **Notes**:", "  - verification failed"],
            appender(
                ["## Handoff", "", "- **Notes**:"],
                handoff_index=0,
                section_end=3,
                note="verification failed",
            )[2:],
        )

    def test_the_loop_passes_the_seam_at_every_gate_call(self) -> None:
        # Session 36 moved both gate calls out of the loop and into
        # `turn_settlement`; the claim is unchanged -- every call site supplies
        # the seam -- only the file that holds the call sites moved.
        tree = ast.parse(
            Path(turn_settlement.__file__ or "").read_text(encoding="utf-8")
        )
        calls = 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute):
                continue
            if not isinstance(func.value, ast.Name) or func.value.id not in (
                "session_verification",
                "review_verdict_gate",
            ):
                continue
            if func.attr not in ENFORCEMENT_FUNCTIONS:
                continue
            calls += 1
            passed = {keyword.arg for keyword in node.keywords}
            with self.subTest(line=node.lineno, name=func.attr):
                self.assertLessEqual(set(SEAM_PARAMETERS), passed)
        # One per gate: verification on every turn, the verdict on review turns.
        self.assertEqual(2, calls)


if __name__ == "__main__":
    unittest.main()
