"""Whole-invocation workflow of the overseer CLI."""

from __future__ import annotations

from typing import Any

from agent_session_loop import (
    cli,
    mailbox_vocabulary,
    overseer_cli,
    overseer_context,
    overseer_decisions,
    overseer_discovery,
    overseer_discovery_inventory,
    overseer_watch,
)
from tests.asl_overseer_cli_fleet import _OverseerCase
from tests.asl_overseer_cli_support import WATCHER

from .support import assert_no_runner_import

ASL_TEST_PORTABLE = True


class InvocationWorkflowTests(_OverseerCase):
    """The seven steps, in order, with each step's output feeding the next."""

    def test_module_does_not_import_the_runner(self) -> None:
        assert_no_runner_import(self, overseer_cli)

    def test_every_leaf_the_skill_names_is_reachable_from_the_parser(self) -> None:
        """The skill documents six commands; the parser has to offer six."""
        for leaf in ("scan", "watch", "inspect", "decide", "act", "reconcile"):
            with self.subTest(leaf=leaf):
                args = self.fleet.parse(
                    *_MINIMAL_ARGV[leaf](str(self.plan), self.question)
                )
                handler = cli.resolve_handler(args)
                self.assertIs(
                    getattr(overseer_cli, f"{leaf}_from_args"),
                    handler,
                    f"asl overseer {leaf} does not reach overseer_cli",
                )

    def test_scan_sees_the_run_without_asking_agentmux(self) -> None:
        status, payload = self.fleet.invoke("scan")

        self.assertEqual(overseer_cli.EXIT_OK, status, payload)
        self.assertTrue(payload["complete"])
        self.assertEqual(1, payload["eligible"])
        self.assertEqual(
            [str(self.plan)], [item["plan_dir"] for item in payload["candidates"]]
        )
        self.assertEqual(
            [], self.fleet.policy.asked, "discovery must not ask for permission"
        )

    def test_watch_asks_agentmux_and_takes_the_lease(self) -> None:
        payload = self.watch()

        sweep = payload["sweeps"][0]
        self.assertEqual(
            [str(self.plan)], [item["plan_dir"] for item in sweep["enrolled"]]
        )
        self.assertEqual([], sweep["excluded"])
        self.assertEqual(1, self.fleet.policy.asked_under(overseer_watch.WATCH_ACCESS))

    def test_inspect_opens_an_incident_and_captures_the_action_identity(self) -> None:
        self.watch()

        payload = self.inspect()

        self.assertTrue(payload["authorized"])
        self.assertTrue(payload["fresh"])
        self.assertGreaterEqual(payload["packet"]["incident_id"], 1)
        self.assertTrue(payload["token"])
        self.assertEqual(
            overseer_context.scope_digest(self._candidate()), payload["scope"]
        )
        self.assertEqual(
            {
                "chars": overseer_context.MAX_EXCERPT_CHARS,
                "records": overseer_context.MAX_EXCERPT_RECORDS,
            },
            payload["expansion_limits"],
        )

    def test_expansion_is_bounded_and_re_asks_for_permission(self) -> None:
        """Context grows because the host named a source, under a ceiling."""
        packet = self.observed()
        before = len(self.fleet.policy.asked)

        status, payload = self.fleet.invoke(
            "inspect",
            str(self.plan),
            "--incident-id",
            str(packet["packet"]["incident_id"]),
            "--expand",
            "questions",
        )

        self.assertEqual(overseer_cli.EXIT_OK, status, payload)
        self.assertEqual(["questions"], [item["kind"] for item in payload["excerpts"]])
        self.assertLessEqual(
            payload["excerpts"][0]["size"], overseer_context.MAX_EXCERPT_CHARS
        )
        self.assertGreater(len(self.fleet.policy.asked), before)

    def test_decide_lists_the_statements_a_claim_has_to_cite(self) -> None:
        packet = self.observed()

        status, payload = self.fleet.invoke(
            "decide",
            str(self.plan),
            "--operation",
            "guidance",
            "--incident-id",
            str(packet["packet"]["incident_id"]),
            "--list-statements",
        )

        self.assertEqual(overseer_cli.EXIT_OK, status, payload)
        self.assertTrue(payload["listed"])
        ids = [item["statement_id"] for item in payload["statements"]]
        self.assertIn(self.fleet.transcript.statement_id(), ids)
        self.assertTrue(
            any(item.startswith(overseer_decisions.STATE_SPACE) for item in ids),
            "the mailbox record should be listed too, as citable corroboration",
        )

    def test_decide_authorizes_on_the_statement_the_host_cited(self) -> None:
        packet = self.observed()

        status, payload = self._decide(packet, "guidance")

        self.assertEqual(overseer_cli.EXIT_OK, status, payload)
        self.assertTrue(payload["authorized"])
        self.assertEqual([], payload["rejected_claims"])
        self.assertIsNone(payload["escalation"])

    def test_act_dispatches_the_operation_and_the_mailbox_shows_it(self) -> None:
        packet = self.observed()
        self._decide(packet, "guidance")

        status, payload = self.act(
            packet,
            "--text",
            "the lint profile is the repo default; carry on",
            "--reviewed-evidence",
            self._reviewed(packet),
            "--claims-file",
            self._claims(),
        )

        self.assertEqual(overseer_cli.EXIT_OK, status, payload)
        self.assertTrue(payload["dispatch"]["performed"], payload["dispatch"]["detail"])
        self.assertIsNone(payload["escalation"])
        kinds = [message.kind for message in self.fleet.messages(self.plan)]
        self.assertIn(mailbox_vocabulary.KIND_GUIDANCE, kinds)

    def test_reconcile_has_nothing_in_doubt_after_a_clean_dispatch(self) -> None:
        packet = self.observed()
        self._decide(packet, "guidance")
        self.act(
            packet,
            "--text",
            "carry on",
            "--reviewed-evidence",
            self._reviewed(packet),
            "--claims-file",
            self._claims(),
        )

        status, payload = self.fleet.invoke("reconcile", str(self.plan))

        self.assertEqual(overseer_cli.EXIT_OK, status, payload)
        self.assertTrue(payload["settled"])
        self.assertEqual([], payload["outcomes"])

    def test_releasing_hands_the_lease_back(self) -> None:
        self.watch()

        status, payload = self.fleet.invoke(
            "watch", "--watcher-id", WATCHER, "--release"
        )

        self.assertEqual(overseer_cli.EXIT_OK, status, payload)
        self.assertEqual(1, payload["released"])

    def test_a_bounded_watch_keeps_its_leases_for_the_act_that_follows(
        self,
    ) -> None:
        """The skill's loop: `watch --for-seconds`, inspect, decide, then act."""
        self.watch("--for-seconds", "1")
        packet = self.inspect()

        status, payload = self.act(
            packet,
            "--text",
            "carry on",
            "--reviewed-evidence",
            self._reviewed(packet),
            "--claims-file",
            self._claims(),
        )

        self.assertEqual(overseer_cli.EXIT_OK, status, payload)
        self.assertTrue(payload["dispatch"]["performed"], payload["dispatch"]["detail"])
        _status, released = self.fleet.invoke(
            "watch", "--watcher-id", WATCHER, "--release"
        )
        self.assertEqual(1, released["released"])

    def test_a_lapsed_lease_asks_for_a_rewatch_rather_than_a_human(self) -> None:
        packet = self.observed()
        self.fleet.invoke("watch", "--watcher-id", WATCHER, "--release")

        status, payload = self.act(packet, "--text", "carry on")

        self.assertEqual(overseer_cli.EXIT_REFUSED, status, payload)
        self.assertEqual("ownership_lost", payload["dispatch"]["refusal"])
        self.assertIsNone(payload["escalation"])
        self.assertTrue(payload["rewatch"])

    def test_a_later_sweep_enrols_a_run_that_started_mid_invocation(self) -> None:
        """`watch while invoked` means a run that appears later joins."""
        self.watch()
        self.fleet.write_run("plan-beta")

        payload = self.watch()

        enrolled = {item["plan_dir"] for item in payload["sweeps"][0]["enrolled"]}
        self.assertEqual(
            {str(self.plan), str(self.fleet.plans_root / "plan-beta")}, enrolled
        )

    # -- helpers -----------------------------------------------------------

    def _candidate(self) -> overseer_discovery.Candidate:
        inventory = overseer_discovery_inventory.build_inventory(
            state_dir=str(self.fleet.state_root)
        )
        return next(
            item for item in inventory.candidates if item.plan_dir == str(self.plan)
        )

    def _claims(self) -> str:
        return self.fleet.claims_file(
            self,
            self.fleet.allowing(
                self.fleet.transcript.statement_id(), "guidance", "reply"
            ),
        )

    def _reviewed(self, packet: dict[str, Any]) -> str:
        return self.fleet.reviewed(
            self.plan, "--incident-id", str(packet["packet"]["incident_id"])
        )

    def _decide(
        self, packet: dict[str, Any], operation: str
    ) -> tuple[int, dict[str, Any]]:
        return self.fleet.invoke(
            "decide",
            str(self.plan),
            "--operation",
            operation,
            "--incident-id",
            str(packet["packet"]["incident_id"]),
            "--reviewed-evidence",
            self._reviewed(packet),
            "--claims-file",
            self._claims(),
        )


#: Minimal argv per leaf, for the reachability test. Kept beside the tests that
#: use it rather than inside the class, so adding a leaf breaks one list.
_MINIMAL_ARGV: dict[str, Any] = {
    "scan": lambda plan, question: ("scan",),
    "watch": lambda plan, question: ("watch", "--watcher-id", WATCHER),
    "inspect": lambda plan, question: ("inspect", plan),
    "decide": lambda plan, question: ("decide", plan),
    "act": lambda plan, question: (
        "act",
        plan,
        "--watcher-id",
        WATCHER,
        "--operation",
        "guidance",
        "--run-id",
        "r",
        "--incident-id",
        "1",
        "--token",
        "t",
        "--scope",
        "s",
    ),
    "reconcile": lambda plan, question: ("reconcile", plan),
}
