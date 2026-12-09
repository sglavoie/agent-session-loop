"""Overseer CLI guarded operations and exit statuses.

Split from tests/test_asl_overseer_cli_invocation.py."""

from __future__ import annotations

import ast
import inspect as inspect_module
import io
import subprocess
import unittest
from contextlib import redirect_stderr
from dataclasses import fields
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    overseer_checkpoint_groups,
    overseer_cli,
    overseer_cli_common,
    overseer_decisions,
    overseer_discovery,
    overseer_discovery_inventory,
    overseer_dispatch,
    overseer_mailbox,
    overseer_resume,
    overseer_verify,
)
from tests.asl_overseer_cli_fleet import _OverseerCase

ASL_TEST_PORTABLE = True


class GuardedOperationTests(_OverseerCase):
    """That the guarded dispatcher is the only route to a mutation."""

    def test_no_adapter_is_prepared_or_executed_in_this_module(self) -> None:
        """Read the module's own AST: there is no second door to find."""
        facade = Path(overseer_cli.__file__)
        sources = [facade, *sorted(facade.parent.glob("overseer_cli_*.py"))]
        called = {
            node.func.attr
            for path in sources
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }

        self.assertNotIn("prepare", called)
        self.assertNotIn("execute", called)
        self.assertIn("dispatch", called)

    def test_the_dispatcher_is_not_a_seam_a_test_could_replace(self) -> None:
        names = {field.name for field in fields(overseer_cli.Seams)}

        self.assertNotIn("dispatch", names)
        self.assertNotIn("registry", names)

    def test_the_registry_holds_only_operations_decisions_can_authorize(self) -> None:
        registry = self._registry()

        self.assertLessEqual(set(registry.adapters), set(overseer_cli.OPERATIONS))
        self.assertEqual(
            set(overseer_decisions.OPERATIONS), set(overseer_cli.OPERATIONS)
        )

    def test_verify_comes_from_the_contract_reading_adapter(self) -> None:
        """The check name is looked up in a plan, so a plan is what it takes."""
        adapter = self._registry().adapter("verify")

        self.assertIsNotNone(adapter)
        self.assertEqual(overseer_verify.__name__, type(adapter).__module__)

    def test_no_seam_can_hand_the_verify_adapter_a_command(self) -> None:
        """`Verify` names a check; nothing on the payload or the seams is argv.

        The property this module has to keep is not "the adapter reads a
        contract" but "there is no other place the argv could come from". Both
        halves are structural: the payload has one field and it is a name, and
        the record this module substitutes its world through has no way to
        express a command either.
        """
        self.assertEqual(
            ["check"],
            [field.name for field in fields(overseer_dispatch.Verify)],
        )
        seams = {field.name for field in fields(overseer_cli.Seams)}
        for forbidden in ("run_check", "argv", "command", "shell", "read_contract"):
            self.assertNotIn(forbidden, seams)

    def test_commit_comes_from_the_durable_group_checkpointer(self) -> None:
        """A crash between two repositories is the case the group exists for."""
        adapter = self._registry().adapter("commit")

        self.assertIsNotNone(adapter)
        self.assertIs(overseer_checkpoint_groups.GroupAdapter, type(adapter))

    def test_the_mail_and_resume_operations_come_from_their_own_modules(self) -> None:
        registry = self._registry()

        self.assertEqual(
            {
                "reply": overseer_mailbox.__name__,
                "guidance": overseer_mailbox.__name__,
                "resume": overseer_resume.__name__,
            },
            {
                name: type(registry.adapter(name)).__module__
                for name in ("reply", "guidance", "resume")
            },
        )

    def test_the_loop_spawns_no_process(self) -> None:
        """Every boundary is injected, so nothing here reaches for a shell."""
        with (
            mock.patch.object(subprocess, "run", side_effect=AssertionError("spawned")),
            mock.patch.object(
                subprocess, "Popen", side_effect=AssertionError("spawned")
            ),
        ):
            packet = self.observed()
            self.fleet.invoke("scan")
            self.fleet.invoke(
                "decide",
                str(self.plan),
                "--incident-id",
                str(packet["packet"]["incident_id"]),
                "--list-statements",
            )
            self.act(packet, "--text", "carry on")
            self.fleet.invoke("reconcile", str(self.plan))

    def test_the_five_operations_are_the_documented_operational_scope(self) -> None:
        self.assertEqual(
            ("reply", "guidance", "verify", "commit", "resume"),
            overseer_cli.OPERATIONS,
        )

    def _registry(self) -> overseer_dispatch.Registry:
        def authority(_action: overseer_dispatch.Action) -> None:
            return None

        # Built the way the leaves build it; never called here, which is the
        # point -- the assertions are about what is registered, not what it does.
        return overseer_cli._adapters(
            authority=authority,
            ledger=self.fleet.open_ledger(state_dir=str(self.fleet.state_root)),
            state_dir=str(self.fleet.state_root),
            seams=self.fleet.seams(),
            timeout=1.0,
        )


class ExitStatusTests(_OverseerCase):
    """Three answers, so an `&&` chain fails closed instead of reading on."""

    def test_a_yes_exits_zero(self) -> None:
        status, _payload = self.fleet.invoke("scan")

        self.assertEqual(0, status)

    def test_a_refusal_exits_one(self) -> None:
        packet = self.observed()

        status, _payload = self.act(packet, "--check", "unit", operation="verify")

        self.assertEqual(1, status)

    def test_a_malformed_invocation_exits_two(self) -> None:
        """A plan discovery never saw is the wrong question, not a refusal."""
        status, payload = self.fleet.invoke(
            "inspect", str(self.fleet.plans_root / "plan-nobody-has")
        )

        self.assertEqual(2, status)
        self.assertEqual("plan_unobserved", payload["reason"])

    def test_a_text_error_names_the_leaf_as_typed(self) -> None:
        error = overseer_cli_common.OverseerCliError("plan_unobserved", "no record")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            status = overseer_cli_common._failure(
                "overseer-inspect", error, as_json=False
            )

        self.assertEqual(2, status)
        self.assertEqual("asl overseer inspect: no record\n", stderr.getvalue())

    def test_a_partial_view_is_a_refusal_not_a_quiet_success(self) -> None:
        """An incomplete sweep must never read as an empty fleet."""
        signature = inspect_module.signature(overseer_cli.scan_from_args)

        self.assertIn("seams", signature.parameters)
        with mock.patch.object(self.fleet, "seams", return_value=self._partial_seams()):
            status, payload = self.fleet.invoke("scan")

        self.assertEqual(1, status)
        self.assertFalse(payload["complete"])

    def test_text_scan_labels_a_record_it_could_not_read(self) -> None:
        """A state dir with no record names no plan; it must not print None."""
        unobserved = overseer_discovery_inventory._unobserved(
            Path("/tmp/state/plan-key"), overseer_discovery.Ownership.unowned()
        )

        def build_inventory(**kwargs: Any) -> overseer_discovery.Inventory:
            inventory = overseer_discovery_inventory.build_inventory(**kwargs)
            return overseer_discovery.Inventory(
                state_root=inventory.state_root,
                candidates=(unobserved,),
                warnings=(),
                complete=False,
            )

        seams = self._partial_seams()
        seams = overseer_cli.Seams(
            **{
                field.name: getattr(seams, field.name)
                for field in fields(seams)
                if field.name != "build_inventory"
            },
            build_inventory=build_inventory,
        )
        with mock.patch.object(self.fleet, "seams", return_value=seams):
            _status, text = self.fleet.render("scan")

        self.assertNotIn("None", text)
        self.assertIn(
            "- (unknown plan; state /tmp/state/plan-key) [unknown: record_unobserved]",
            text,
        )

    def _partial_seams(self) -> overseer_cli.Seams:
        def build_inventory(**kwargs: Any) -> overseer_discovery.Inventory:
            inventory = overseer_discovery_inventory.build_inventory(**kwargs)
            return overseer_discovery.Inventory(
                state_root=inventory.state_root,
                candidates=inventory.candidates,
                warnings=("one plan's state directory could not be read",),
                complete=False,
            )

        seams = self.fleet.seams()
        return overseer_cli.Seams(
            open_ledger=seams.open_ledger,
            build_inventory=build_inventory,
            authorize=seams.authorize,
            inspect_run=seams.inspect_run,
            read_mailbox=seams.read_mailbox,
            read_history=seams.read_history,
            utc_now=seams.utc_now,
            utc_iso_now=seams.utc_iso_now,
            sleep=seams.sleep,
        )


if __name__ == "__main__":
    unittest.main()
