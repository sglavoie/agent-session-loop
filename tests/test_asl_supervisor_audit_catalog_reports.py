"""Agent catalog bounding, listing and widening."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from agent_session_loop import (
    supervisor_audit_agent,
)
from agent_session_loop.assurance_models_primitives import (
    canonical_json_bytes,
    issue_id_number,
)
from agent_session_loop.assurance_models_vocab import (
    RUBRIC_LANES,
)
from agent_session_loop.assurance_projection import CatalogEntry, IdentityCatalog


def _catalog_entry(number: int, *, last_seen_at: str) -> CatalogEntry:
    return CatalogEntry(
        issue_id=f"ASI-{number}",
        state="open",
        severity="medium",
        category="identity",
        component="workspace-registry",
        invariant_key=f"identity.invariant-{number:04d}",
        lane="identity-authority",
        summary="The registry named a repository the manifest never declared. " * 8,
        fingerprints=(f"{number:064d}",),
        identity_keys=(),
        primary_identity_key=None,
        localization=(),
        summary_tokens=(),
        invariant_tokens=(),
        occurrence_count=1,
        first_seen_at="2026-01-01T00:00:00+00:00",
        last_seen_at=last_seen_at,
    )


class AgentCatalogTests(unittest.TestCase):
    """The supplied catalog is bounded, ordered, and honest about what it drops."""

    def _catalog(self, count: int) -> IdentityCatalog:
        return IdentityCatalog(
            entries=tuple(
                _catalog_entry(
                    number, last_seen_at=f"2026-02-{number % 28 + 1:02d}T00:00:00+00:00"
                )
                for number in range(1, count + 1)
            )
        )

    def test_a_small_catalog_is_supplied_whole(self) -> None:
        supplied = supervisor_audit_agent.build_agent_catalog(self._catalog(5))

        self.assertEqual(5, len(supplied.entries))
        self.assertEqual((), supplied.omitted)
        self.assertEqual(0, supplied.to_dict()["omitted"])

    def test_a_large_catalog_is_bounded_and_reports_what_it_dropped(self) -> None:
        catalog = self._catalog(1000)

        supplied = supervisor_audit_agent.build_agent_catalog(catalog)
        rendered = json.dumps(supplied.to_dict(), separators=(",", ":"))

        self.assertLessEqual(
            len(rendered.encode("utf-8")),
            supervisor_audit_agent.MAX_AGENT_CATALOG_BYTES,
        )
        self.assertTrue(supplied.omitted)
        self.assertEqual(
            len(catalog.entries), len(supplied.entries) + len(supplied.omitted)
        )
        self.assertEqual(len(supplied.omitted), supplied.to_dict()["omitted"])
        self.assertEqual(set(), supplied.issue_ids.intersection(supplied.omitted))

    def test_the_bound_is_spent_on_the_most_recently_seen_issues(self) -> None:
        catalog = IdentityCatalog(
            entries=(
                _catalog_entry(1, last_seen_at="2026-01-01T00:00:00+00:00"),
                _catalog_entry(2, last_seen_at="2026-06-01T00:00:00+00:00"),
                _catalog_entry(3, last_seen_at="2026-03-01T00:00:00+00:00"),
            )
        )
        whole = supervisor_audit_agent.build_agent_catalog(catalog)
        # Room for the whole listing less one entry and the comma before it.
        bound = len(canonical_json_bytes(whole.to_dict())) - len(
            canonical_json_bytes(whole.entries[0].to_dict())
        )

        with mock.patch.object(
            supervisor_audit_agent, "MAX_AGENT_CATALOG_BYTES", bound
        ):
            supplied = supervisor_audit_agent.build_agent_catalog(catalog)

        self.assertEqual(["ASI-2", "ASI-3"], [e.issue_id for e in supplied.entries])
        self.assertEqual(("ASI-1",), supplied.omitted)

    def test_supplied_entries_are_listed_in_issue_order(self) -> None:
        supplied = supervisor_audit_agent.build_agent_catalog(self._catalog(30))

        self.assertEqual(
            [f"ASI-{number}" for number in range(1, 31)],
            [entry.issue_id for entry in supplied.entries],
        )

    def test_the_digest_names_the_whole_catalog_not_the_sample(self) -> None:
        catalog = self._catalog(1000)

        supplied = supervisor_audit_agent.build_agent_catalog(catalog)

        self.assertTrue(supplied.omitted)
        self.assertEqual(catalog.digest, supplied.digest)

    def test_an_omitted_issue_is_refused_without_being_denied(self) -> None:
        catalog = self._catalog(1000)
        supplied = supervisor_audit_agent.build_agent_catalog(catalog)
        omitted = supplied.omitted[0]
        reply = json.dumps(
            {
                "schema_version": supervisor_audit_agent.AGENT_OUTPUT_SCHEMA_VERSION,
                "lanes": [
                    {
                        "lane": lane,
                        "status": "pass",
                        "summary": f"{lane} judged from the recorded evidence",
                        "evidence": ["run:supervisor-audit-input.json"],
                    }
                    for lane in RUBRIC_LANES
                ],
                "findings": [
                    {
                        "lane": "identity-authority",
                        "severity": "medium",
                        "category": "identity",
                        "component": "workspace-registry",
                        "invariant_key": "identity.agent-observed-drift",
                        "summary": "The registry named an undeclared repository.",
                        "recommendation": "Re-derive the registry.",
                        "evidence": ["run:supervisor-audit-input.json"],
                        "identity": {"decision": "existing", "issue_id": omitted},
                    }
                ],
            }
        )

        with self.assertRaises(supervisor_audit_agent.AgentOutputError) as raised:
            supervisor_audit_agent.parse_agent_audit(
                f"```json\n{reply}\n```",
                declared=["run:supervisor-audit-input.json"],
                catalog=supplied,
            )

        self.assertEqual("invalid-reference", raised.exception.outcome)
        self.assertIn("size bound kept", raised.exception.detail)
        self.assertNotIn("does not list", raised.exception.detail)

    def test_a_candidate_the_bound_dropped_is_promoted_for_the_retry(self) -> None:
        catalog = self._catalog(1000)
        supplied = supervisor_audit_agent.build_agent_catalog(catalog)
        omitted = supplied.omitted[0]

        widened = supervisor_audit_agent.widen_agent_catalog(
            supplied, catalog, [omitted]
        )

        self.assertIn(omitted, widened.issue_ids)
        self.assertNotIn(omitted, widened.omitted)
        self.assertEqual(len(supplied.entries) + 1, len(widened.entries))
        self.assertEqual(len(supplied.omitted) - 1, len(widened.omitted))
        self.assertEqual(
            sorted(widened.entries, key=lambda entry: issue_id_number(entry.issue_id)),
            list(widened.entries),
        )

    def test_widening_restates_the_same_inbox_and_keeps_the_digest(self) -> None:
        catalog = self._catalog(1000)
        supplied = supervisor_audit_agent.build_agent_catalog(catalog)

        widened = supervisor_audit_agent.widen_agent_catalog(
            supplied, catalog, list(supplied.omitted[:3])
        )

        self.assertEqual(supplied.digest, widened.digest)
        self.assertEqual(
            len(catalog.entries), len(widened.entries) + len(widened.omitted)
        )

    def test_widening_toward_a_listed_or_unknown_issue_changes_nothing(self) -> None:
        catalog = self._catalog(5)
        supplied = supervisor_audit_agent.build_agent_catalog(catalog)

        self.assertIs(
            supplied,
            supervisor_audit_agent.widen_agent_catalog(supplied, catalog, ["ASI-1"]),
        )
        self.assertIs(
            supplied,
            supervisor_audit_agent.widen_agent_catalog(supplied, catalog, ["ASI-4242"]),
        )
