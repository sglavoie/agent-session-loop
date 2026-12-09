"""Validator diagnostics reaching the supervisor audit bundle."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import (
    contracts,
    plans_session_ids,
    review,
    review_session_contract,
    supervisor_audit_evidence_collector,
    supervisor_audit_evidence_constants,
    supervisor_audit_evidence_models,
    verification_checks,
    verification_cli,
    verification_diagnostics,
)
from tests.support_supervisor_audit import RunHistoryFixture


class ValidatorDiagnosticProjectionTests(RunHistoryFixture, unittest.TestCase):
    """ASI-105: a rejected review gate must say which requirement failed.

    Its structured reason used to reach the bundle three ways and be lost in
    all three: the inline ``detail`` truncated behind a ~2 KB ``python3 -c``
    argv, the ``stderr`` preview content-stubbed, and the artifact holding the
    full stream named but never indexed as evidence.
    """

    def _rejected_gate(self, history: tuple[Path, Path, Path, Path]) -> dict[str, Any]:
        """Run the real generated gate against a heading-less review artifact.

        The command is taken from the runner's own rendering and stamped by the
        runner's own authenticator, because a diagnostic only reaches a bundle
        for a gate the runner generated.
        """
        _, plan_dir, _, run_dir = history
        review_path = plan_dir / review.FINAL_REVIEW_FILENAME
        review_path.write_text("no heading anywhere here\n", encoding="utf-8")
        payload = next(
            item
            for item in review_session_contract._generated_review_gate_payloads(
                plan_dir=plan_dir
            )
            if item["name"] == "final-review-output-evidence-based"
        )
        contract = review_session_contract._authenticated_generated_review_contract(
            contracts.CompletionContract(
                session_id=plans_session_ids.parse_session_id("1"),
                done_when=("reviewed",),
                verify=contracts.VerifyRecipe(
                    checks=(
                        contracts.CommandCheck(
                            name=payload["name"],
                            argv=tuple(payload["argv"]),
                            timeout_seconds=float(payload["timeout_seconds"]),
                            cwd=payload["cwd"],
                        ),
                    )
                ),
            ),
            plan_dir=plan_dir,
        )
        turn_dir = run_dir / "turn-0001-01"
        result = verification_checks.run_check(
            contract.verify.checks[0],
            repo_root=run_dir,
            artifact_dir=turn_dir / "verification",
        )
        self.assertEqual("fail", result.status)
        payload = self._read_result(run_dir)
        payload["verification"] = {
            "passed": False,
            "checks": [verification_cli._check_result_payload(result)],
        }
        self._write_result(turn_dir, payload)
        return verification_cli._check_result_payload(result)

    def test_the_bundle_carries_the_reason_the_streams_cannot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            recorded = self._rejected_gate(history)

            check = self._bundle(history).payload["turns"][0]["result"]["verification"][
                "checks"
            ][0]

            self.assertEqual(
                {
                    "check": "final-review-output-evidence-based",
                    "reason": "missing-required-heading",
                },
                check["failure_diagnostic"],
            )
            # The two surfaces it had to survive: the stream is still withheld
            # as application content, and the detail no longer spends its inline
            # budget on the gate's own kilobytes of argv, so the reason arrives
            # whole instead of at the edge of a truncation.
            self.assertIn(
                supervisor_audit_evidence_constants.REASON_APPLICATION_CONTENT,
                check["stderr"],
            )
            self.assertIn("missing-required-heading", check["detail"])
            self.assertNotIn("path_re", check["detail"])
            self.assertEqual(recorded["detail"], check["detail"])
            self.assertLess(
                len(check["detail"]),
                supervisor_audit_evidence_constants.MAX_INLINE_STRING_BYTES,
            )

    def test_the_failed_gate_stderr_artifact_is_indexed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))
            self._rejected_gate(history)

            evidence = self._bundle(history).payload["evidence"]

            entry = next(
                item
                for item in evidence
                if item["locator"].endswith(
                    "final-review-output-evidence-based-stderr.gz"
                )
            )
            self.assertEqual("artifact", entry["kind"])
            self.assertEqual(
                "final-review-output-evidence-based stderr", entry["detail"]
            )

    def test_a_passing_check_indexes_no_stream_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            history = self._history(Path(tmp))

            evidence = self._bundle(history).payload["evidence"]

            self.assertFalse([item for item in evidence if ".gz" in item["locator"]])

    # --- Application-content boundary on failed-command diagnostics ---
    # A rejection reaching the bundle as structure is a promotion, and only
    # ASL's own gates are promoted. Neither what a forger attaches to a copied
    # marker nor what an ordinary failed command prints may cross with it.

    APPLICATION_TEXT = "internal proprietary application text"

    #: Application content shaped exactly like a generated gate's own values.
    APPLICATION_TOKEN = "INTERNAL_PROPRIETARY_TOKEN_ABC123"

    #: A name the runner gives one of its generated review gates.
    GATE = "final-review-artifact-consistent"

    def _recorded_command(
        self,
        history: tuple[Path, Path, Path, Path],
        stderr_line: str,
        *,
        name: str = "user-authored-command",
        generated_gate: bool = False,
    ) -> dict[str, Any]:
        """Record one real failed command and project it through a bundle."""
        _, _, _, run_dir = history
        turn_dir = run_dir / "turn-0001-01"
        result = verification_checks.run_check(
            contracts.CommandCheck(
                name=name,
                argv=(
                    "python3",
                    "-c",
                    f"import sys; sys.stderr.write({stderr_line!r}); sys.exit(1)",
                ),
                timeout_seconds=60.0,
                generated_gate=generated_gate,
            ),
            repo_root=run_dir,
            artifact_dir=turn_dir / "verification",
        )
        payload = self._read_result(run_dir)
        payload["verification"] = {
            "passed": False,
            "checks": [verification_cli._check_result_payload(result)],
        }
        self._write_result(turn_dir, payload)
        return self._bundle(history).payload["turns"][0]["result"]["verification"][
            "checks"
        ][0]

    def _marked_line(self, **fields: Any) -> str:
        """One rejection line carrying the exact public marker literal."""
        return (
            json.dumps(
                {
                    **fields,
                    verification_diagnostics.FAILURE_DIAGNOSTIC_MARKER_KEY: (
                        verification_diagnostics.FAILURE_DIAGNOSTIC_MARKER_VALUE
                    ),
                },
                sort_keys=True,
            )
            + "\n"
        )

    def test_a_gates_extra_field_is_withheld_as_application_content(self) -> None:
        line = self._marked_line(
            check=self.GATE,
            reason="artifact-unparsable",
            customer_payload=self.APPLICATION_TEXT,
        )
        with tempfile.TemporaryDirectory() as tmp:
            check = self._recorded_command(
                self._history(Path(tmp)), line, name=self.GATE, generated_gate=True
            )

            diagnostic = check["failure_diagnostic"]
            self.assertEqual(self.GATE, diagnostic["check"])
            self.assertEqual("artifact-unparsable", diagnostic["reason"])
            self.assertIn(
                supervisor_audit_evidence_constants.REASON_APPLICATION_CONTENT,
                diagnostic["customer_payload"],
            )
            self.assertNotIn(self.APPLICATION_TEXT, json.dumps(check))

    def test_a_copied_marker_carries_no_application_token(self) -> None:
        """Copying the public marker buys neither provenance nor a content route.

        The forger's own check is not a gate the runner generates, and the
        token is shaped like a gate's own values, so the shape bound that used
        to guard these two fields would have let it through. What denies it is
        the closed vocabulary, on both the parse side and the collector's.
        """
        cases = {
            "token-in-reason": {
                "check": "user-authored-command",
                "reason": self.APPLICATION_TOKEN,
            },
            "token-in-check": {
                "check": self.APPLICATION_TOKEN,
                "reason": "artifact-missing",
            },
        }
        for label, fields in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                check = self._recorded_command(
                    self._history(Path(tmp)), self._marked_line(**fields)
                )

                self.assertIsNone(check["failure_diagnostic"])
                self.assertEqual("command exited 1: python3", check["detail"])
                self.assertNotIn(self.APPLICATION_TOKEN, json.dumps(check))

    def test_a_generated_gate_name_reaches_the_bundle_as_nothing(self) -> None:
        """The collision the finding describes, projected all the way through.

        A hand-authored command may be named after a generated gate and may
        print that gate's marker and one of its real reasons; only the runner's
        own recipe is a gate, so the bundle carries neither the diagnostic nor
        a diagnostic-led detail.
        """
        line = self._marked_line(check=self.GATE, reason="artifact-missing")
        with tempfile.TemporaryDirectory() as tmp:
            check = self._recorded_command(
                self._history(Path(tmp)), line, name=self.GATE
            )

            self.assertIsNone(check["failure_diagnostic"])
            self.assertEqual("command exited 1: python3", check["detail"])

    def test_the_collector_stubs_a_token_in_either_diagnostic_field(self) -> None:
        """The boundary holds for a diagnostic the collector did not parse.

        ``_Collector.redact`` is the last gate before the bundle and is reached
        by recorded evidence the current parser never saw, so it re-derives the
        vocabulary rather than trusting that promotion already checked it.
        """
        roots = supervisor_audit_evidence_models.EvidenceRoots.build(
            run_dir=Path.cwd(), state_dir=Path.cwd(), plan_dir=Path.cwd()
        )
        for field in ("check", "reason"):
            with self.subTest(field=field):
                diagnostic = {"check": self.GATE, "reason": "artifact-missing"}
                diagnostic[field] = self.APPLICATION_TOKEN

                projected = supervisor_audit_evidence_collector._Collector(
                    roots
                ).redact({"failure_diagnostic": diagnostic})

                self.assertNotIn(self.APPLICATION_TOKEN, json.dumps(projected))
                self.assertIn(
                    supervisor_audit_evidence_constants.REASON_APPLICATION_CONTENT,
                    projected["failure_diagnostic"][field],
                )

    def test_the_collector_withholds_a_nested_diagnostic_field(self) -> None:
        """A vocabulary is a set, and a recorded bundle may hold anything.

        The collector reads evidence the current parser never produced, so a
        control-plane field holding a structure has to be withheld rather than
        raising on the membership test that guards it.
        """
        roots = supervisor_audit_evidence_models.EvidenceRoots.build(
            run_dir=Path.cwd(), state_dir=Path.cwd(), plan_dir=Path.cwd()
        )

        projected = supervisor_audit_evidence_collector._Collector(roots).redact(
            {
                "failure_diagnostic": {
                    "check": {"nested": self.APPLICATION_TEXT},
                    "reason": ["artifact-missing"],
                }
            }
        )

        self.assertNotIn(self.APPLICATION_TEXT, json.dumps(projected))
        for field in ("check", "reason"):
            self.assertIn(
                supervisor_audit_evidence_constants.REASON_APPLICATION_CONTENT,
                projected["failure_diagnostic"][field],
            )

    def test_a_plain_failed_command_leaves_no_text_in_the_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            check = self._recorded_command(
                self._history(Path(tmp)), f"{self.APPLICATION_TEXT}\n"
            )

            self.assertIsNone(check["failure_diagnostic"])
            self.assertEqual("command exited 1: python3", check["detail"])
            self.assertIn(
                supervisor_audit_evidence_constants.REASON_APPLICATION_CONTENT,
                check["stderr"],
            )
            self.assertNotIn(self.APPLICATION_TEXT, json.dumps(check))


if __name__ == "__main__":
    unittest.main()
