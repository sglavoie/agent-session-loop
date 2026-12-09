"""Audit run flags, validation and role resolution.

Split from tests/test_asl_supervisor_audit_run_config.py."""

from __future__ import annotations

import argparse
import io
import unittest
from contextlib import redirect_stderr

from agent_session_loop import (
    run_flags,
    supervisor_audit,
)
from agent_session_loop.assurance_models_primitives import AssuranceError
from agent_session_loop.assurance_models_vocab import (
    MAX_AUDIT_ATTEMPT_RECORDS,
    MAX_AUDIT_ATTEMPTS,
    MAX_AUDIT_DELIVERY_ATTEMPTS,
    MAX_AUDIT_SHRINK_ATTEMPTS,
)
from tests.support_supervisor_audit import namespace, parse


class AuditFlagSurfaceTests(unittest.TestCase):
    """The audit flags reach the CLI, supervisor, and resume parsers."""

    def test_cli_defaults_enable_audit_with_the_default_timeout(self) -> None:
        args = parse(["run", "/tmp/plan"])

        self.assertTrue(args.supervisor_audit)
        self.assertEqual(600, args.audit_timeout)
        self.assertIsNone(args.audit_harness)
        self.assertIsNone(args.audit_harness_model)
        self.assertIsNone(args.audit_effort)

    def test_cli_accepts_every_audit_flag(self) -> None:
        args = parse(
            [
                "run",
                "/tmp/plan",
                "--audit-harness",
                "claude",
                "--audit-harness-model",
                "claude-opus-4",
                "--audit-effort",
                "high",
                "--audit-timeout",
                "900",
                "--no-supervisor-audit",
            ]
        )

        self.assertEqual("claude", args.audit_harness)
        self.assertEqual("claude-opus-4", args.audit_harness_model)
        self.assertEqual("high", args.audit_effort)
        self.assertEqual(900, args.audit_timeout)
        self.assertFalse(args.supervisor_audit)

    def test_enable_and_disable_are_mutually_exclusive(self) -> None:
        stderr = io.StringIO()

        with redirect_stderr(stderr), self.assertRaises(SystemExit):
            parse(["run", "/tmp/plan", "--supervisor-audit", "--no-supervisor-audit"])

    def test_supervisor_mode_strips_audit_defaults(self) -> None:
        # The helper must be able to tell an omitted flag from an explicit one,
        # so no audit flag may carry a meaningful default there.
        parser = argparse.ArgumentParser(prog="asl run", add_help=False)
        run_flags.add_run_arguments(parser, mode="supervisor")

        args = parser.parse_args(["/tmp/plan"])

        self.assertIsNone(args.supervisor_audit)
        self.assertIsNone(args.audit_timeout)
        self.assertIsNone(args.audit_harness)

    def test_resume_mode_suppresses_unset_audit_flags(self) -> None:
        parser = argparse.ArgumentParser(prog="asl run", add_help=False)
        run_flags.add_run_arguments(parser, mode="resume")

        args = parser.parse_args(["/tmp/plan", "--audit-effort", "low"])

        self.assertEqual({"plan_dir", "audit_effort"}, set(vars(args)))


class AuditValidationTests(unittest.TestCase):
    """Cross-flag rules shared by the runner and the supervisor helper."""

    def test_audit_harness_equal_to_implementation_is_rejected(self) -> None:
        errors = run_flags.validate_run_namespace(
            namespace(harness="codex", audit_harness="codex")
        )

        self.assertEqual(
            ["--audit-harness must differ from --harness (both set to 'codex')"],
            [error.message for error in errors],
        )

    def test_audit_harness_may_equal_review_harness(self) -> None:
        errors = run_flags.validate_run_namespace(
            namespace(harness="codex", review_harness="claude", audit_harness="claude")
        )

        self.assertEqual([], errors)

    def test_audit_harness_model_does_not_require_audit_harness(self) -> None:
        # An explicit audit model also overrides the model an inherited review
        # role would have supplied, so it is meaningful on its own.
        errors = run_flags.validate_run_namespace(
            namespace(
                harness="codex",
                review_harness="claude",
                audit_harness_model="claude-opus-4",
            )
        )

        self.assertEqual([], errors)

    def test_audit_timeout_must_be_positive(self) -> None:
        errors = run_flags.validate_run_namespace(namespace(audit_timeout=0))

        self.assertEqual(
            ["--audit-timeout must be a positive integer; got '0'"],
            [error.message for error in errors],
        )

    def test_partial_namespace_validates_cleanly(self) -> None:
        self.assertEqual(
            [], run_flags.validate_run_namespace(argparse.Namespace(plan_dir="/tmp/p"))
        )


class AuditRoleResolutionTests(unittest.TestCase):
    """Resolving the independent role from the effective run configuration."""

    def _role(self, **overrides: object):
        return supervisor_audit.plan_audit(namespace(**overrides)).role

    def test_explicit_audit_harness_wins_over_the_review_harness(self) -> None:
        role = self._role(
            harness="codex", review_harness="claude", audit_harness="copilot"
        )

        self.assertEqual("copilot", role.harness)
        self.assertEqual("explicit", role.source)
        self.assertEqual("codex", role.implementation_harness)

    def test_inherited_review_role_inherits_its_model(self) -> None:
        role = self._role(
            harness="codex",
            review_harness="claude",
            review_harness_model="claude-opus-4",
        )

        self.assertEqual("claude", role.harness)
        self.assertEqual("review", role.source)
        self.assertEqual("claude-opus-4", role.model)

    def test_explicit_audit_model_wins_over_the_inherited_model(self) -> None:
        role = self._role(
            harness="codex",
            review_harness="claude",
            review_harness_model="claude-opus-4",
            audit_harness_model="claude-sonnet-4",
        )

        self.assertEqual("claude", role.harness)
        self.assertEqual("review", role.source)
        self.assertEqual("claude-sonnet-4", role.model)

    def test_explicit_audit_model_wins_over_the_harness_native_model(self) -> None:
        explicit = self._role(harness="codex", audit_harness="claude")
        overridden = self._role(
            harness="codex",
            audit_harness="claude",
            audit_harness_model="claude-opus-4",
        )

        # No model request means the audit harness native default.
        self.assertIsNone(explicit.model)
        self.assertEqual("claude-opus-4", overridden.model)

    def test_audit_effort_is_independent_of_the_implementation_effort(self) -> None:
        inherited = self._role(harness="codex", review_harness="claude", effort="high")
        explicit = self._role(
            harness="codex", review_harness="claude", audit_effort="low"
        )

        self.assertIsNone(inherited.effort)
        self.assertEqual("low", explicit.effort)

    def test_no_review_and_no_audit_harness_yields_no_role(self) -> None:
        self.assertIsNone(self._role(harness="codex"))

    def test_a_role_equal_to_the_implementation_harness_is_never_resolved(
        self,
    ) -> None:
        # Validation rejects the flag combination, and resolution refuses it a
        # second time so no path can reach a self-auditing role.
        config = supervisor_audit.AuditConfig(harness="codex")

        self.assertIsNone(
            supervisor_audit.resolve_role(config, implementation_harness="codex")
        )

    def test_an_unpermitted_audit_harness_is_refused_at_resolution(self) -> None:
        # `asl assurance process-pending --audit-harness` takes a free string,
        # so the closed vocabulary is applied where the role is built rather
        # than trusted from the flag.
        config = supervisor_audit.AuditConfig(harness="gpt")

        with self.assertRaises(AssuranceError):
            supervisor_audit.resolve_role(config, implementation_harness="codex")

    def test_an_unpermitted_implementation_harness_is_refused_at_resolution(
        self,
    ) -> None:
        config = supervisor_audit.AuditConfig(harness="codex")

        with self.assertRaises(AssuranceError):
            supervisor_audit.resolve_role(config, implementation_harness="gpt")

    def test_an_equal_unpermitted_pair_is_refused_rather_than_read_as_no_role(
        self,
    ) -> None:
        # Equality alone does not mean "no independent role": two names outside
        # the vocabulary describe a malformed configuration, so the closed
        # vocabulary is applied before the pair is compared.
        config = supervisor_audit.AuditConfig(harness="gpt")

        with self.assertRaises(AssuranceError):
            supervisor_audit.resolve_role(config, implementation_harness="gpt")

    def test_the_role_model_rejects_a_self_audit(self) -> None:
        with self.assertRaises(AssuranceError):
            supervisor_audit.AuditRole(
                harness="codex",
                implementation_harness="codex",
                source="explicit",
                timeout_seconds=600.0,
            )

    def test_the_timeout_applies_to_each_attempt_independently(self) -> None:
        role = self._role(harness="codex", review_harness="claude", audit_timeout=900)

        self.assertEqual(900.0, role.timeout_seconds)
        self.assertEqual(
            (900.0,) * MAX_AUDIT_ATTEMPT_RECORDS,
            supervisor_audit.attempt_timeouts(role),
        )

    def test_answer_delivery_and_shrink_budgets_are_separate(self) -> None:
        # Three different failures, three budgets: a bad answer is the agent's
        # doing and stays cheap, an undelivered request is the provider's and
        # gets its own longer budget, and a request refused for size is the
        # caller's own and buys exactly one smaller retry. The record cap admits
        # all three spent in full, so no attempt an audit really made is
        # unrecordable.
        self.assertEqual(2, MAX_AUDIT_ATTEMPTS)
        self.assertEqual(4, MAX_AUDIT_DELIVERY_ATTEMPTS)
        self.assertEqual(1, MAX_AUDIT_SHRINK_ATTEMPTS)
        self.assertEqual(
            MAX_AUDIT_ATTEMPTS
            + MAX_AUDIT_DELIVERY_ATTEMPTS
            + MAX_AUDIT_SHRINK_ATTEMPTS,
            MAX_AUDIT_ATTEMPT_RECORDS,
        )
