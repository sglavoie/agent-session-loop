"""Issue catalog tests."""

from __future__ import annotations

from agent_session_loop import assurance_ledger as ledger
from agent_session_loop import (
    assurance_models_inbox,
)
from agent_session_loop import assurance_projection as projection
from tests.support_asl_assurance_projection import (
    LAST_TIMESTAMP,
    LATER_TIMESTAMP,
    OTHER_RUN_ID,
    RUN_ID,
    TIMESTAMP,
    ProjectionTestCase,
    _finding,
    _publication,
)


class CatalogTests(ProjectionTestCase):
    def open_every_state(self) -> None:
        self.publish(
            _publication(
                findings=(
                    _finding(),
                    _finding(invariant_key="scope.no-escape"),
                    _finding(invariant_key="commit.guarded"),
                    _finding(invariant_key="wait.lease-held"),
                )
            )
        )
        for issue_id, kind in (
            ("ASI-2", "resolve"),
            ("ASI-3", "dismiss"),
            ("ASI-4", "accept-risk"),
        ):
            projection.record_disposition(
                issue_id, kind, state_dir=self.state_dir, recorded_at=LATER_TIMESTAMP
            )

    def test_the_catalog_covers_every_lifecycle_state(self) -> None:
        self.open_every_state()

        catalog = self.read().catalog

        self.assertEqual(
            ["ASI-1", "ASI-2", "ASI-3", "ASI-4"],
            [entry.issue_id for entry in catalog.entries],
        )
        self.assertEqual(
            ["open", "resolved", "dismissed", "accepted-risk"],
            [entry.state for entry in catalog.entries],
        )

    def test_an_entry_carries_the_finding_a_recurrence_is_matched_against(self) -> None:
        self.publish(_publication())

        entry = self.read().catalog.entry("ASI-1")

        self.assertEqual(_finding().fingerprint, entry.fingerprint)
        self.assertEqual("retry.budget-respected", entry.invariant_key)
        self.assertEqual("agent_session_loop/runner.py", entry.component)
        self.assertEqual("high", entry.severity)
        self.assertEqual(1, entry.occurrence_count)
        self.assertEqual(TIMESTAMP, entry.first_seen_at)

    def test_the_catalog_of_an_empty_inbox_is_empty(self) -> None:
        catalog = self.read().catalog
        self.assertEqual((), catalog.entries)
        self.assertIsNone(catalog.entry("ASI-1"))

    def test_every_fingerprint_a_merge_gathered_indexes_the_owner(self) -> None:
        self.open_two_issues()
        absorbed = _finding().fingerprint
        projection.record_merge(
            "ASI-1", "ASI-2", state_dir=self.state_dir, recorded_at=LAST_TIMESTAMP
        )

        catalog = self.read().catalog

        self.assertEqual("ASI-2", catalog.issue_for_fingerprint(absorbed))
        self.assertEqual(
            "ASI-2",
            catalog.issue_for_fingerprint(
                _finding(invariant_key="scope.no-escape").fingerprint
            ),
        )

    def test_a_merged_away_id_names_no_entry(self) -> None:
        self.open_two_issues()
        projection.record_merge(
            "ASI-1", "ASI-2", state_dir=self.state_dir, recorded_at=LAST_TIMESTAMP
        )
        catalog = self.read().catalog
        self.assertIsNone(catalog.entry("ASI-1"))
        self.assertIsNotNone(catalog.entry("ASI-2"))

    def test_an_identity_key_indexes_the_issue_that_owns_it(self) -> None:
        self.open_two_issues()
        projection.record_merge(
            "ASI-1", "ASI-2", state_dir=self.state_dir, recorded_at=LAST_TIMESTAMP
        )

        catalog = self.read().catalog

        self.assertEqual("ASI-2", catalog.issue_for_identity_key("issue.asi-1"))
        self.assertEqual("ASI-2", catalog.issue_for_identity_key("issue.asi-2"))
        self.assertIsNone(catalog.issue_for_identity_key("issue.asi-9"))

    def test_an_invariant_gathers_every_issue_that_broke_it(self) -> None:
        self.publish(
            _publication(
                findings=(
                    _finding(),
                    _finding(component="agent_session_loop/state.py"),
                    _finding(invariant_key="scope.no-escape"),
                )
            )
        )

        catalog = self.read().catalog

        self.assertEqual(
            ("ASI-1", "ASI-2"), catalog.issues_with_invariant("retry.budget-respected")
        )
        self.assertEqual(("ASI-3",), catalog.issues_with_invariant("scope.no-escape"))
        self.assertEqual((), catalog.issues_with_invariant("never.seen"))

    def test_localization_is_indexed_by_file_rather_than_by_line(self) -> None:
        self.publish(
            _publication(
                findings=(
                    _finding(
                        localization=(
                            "agent_session_loop/runner.py:8129",
                            "agent_session_loop/runner.py:8140",
                        )
                    ),
                    _finding(
                        invariant_key="scope.no-escape",
                        localization=("agent_session_loop/runner.py:12",),
                    ),
                    _finding(
                        invariant_key="commit.guarded",
                        localization=("agent_session_loop/state.py:4",),
                    ),
                )
            )
        )

        catalog = self.read().catalog

        # One file named twice in one finding is one place to look.
        self.assertEqual(
            ("agent_session_loop/runner.py",), catalog.entry("ASI-1").localization
        )
        self.assertEqual(
            ("ASI-1", "ASI-2"),
            catalog.issues_localized_at("agent_session_loop/runner.py:9999"),
        )
        self.assertEqual(
            ("ASI-3",), catalog.issues_localized_at("agent_session_loop/state.py")
        )

    def test_a_finding_without_a_localization_is_indexed_by_nothing(self) -> None:
        self.publish(_publication())
        catalog = self.read().catalog
        self.assertEqual((), catalog.entry("ASI-1").localization)
        self.assertEqual({}, dict(catalog.by_localization))

    def test_summary_tokens_gather_two_wordings_of_one_defect(self) -> None:
        self.publish(
            _publication(
                findings=(
                    _finding(),
                    _finding(
                        invariant_key="scope.no-escape",
                        summary="The budget was exhausted before that retry.",
                    ),
                    _finding(
                        invariant_key="commit.guarded",
                        summary="A commit landed outside the write scope.",
                    ),
                )
            )
        )

        catalog = self.read().catalog

        self.assertEqual(
            ("after", "budget", "exhausted", "ran", "retry"),
            catalog.entry("ASI-1").summary_tokens,
        )
        self.assertEqual(
            ("ASI-1", "ASI-2"),
            catalog.issues_sharing_summary_tokens(("budget", "exhausted")),
        )
        self.assertEqual(
            ("ASI-3",), catalog.issues_sharing_summary_tokens(("scope", "commit"))
        )
        self.assertEqual((), catalog.issues_sharing_summary_tokens(()))

    def test_the_digest_survives_a_defect_merely_recurring(self) -> None:
        self.publish(_publication())
        before = self.read().catalog

        self.publish(
            _publication(run_id=OTHER_RUN_ID, completed_at=LATER_TIMESTAMP),
            recorded_at=LATER_TIMESTAMP,
        )
        after = self.read().catalog

        self.assertEqual(2, after.entry("ASI-1").occurrence_count)
        self.assertEqual(LATER_TIMESTAMP, after.entry("ASI-1").last_seen_at)
        self.assertEqual(before.digest, after.digest)

    def test_a_lifecycle_move_changes_the_digest(self) -> None:
        self.publish(_publication())
        before = self.read().catalog.digest

        projection.record_disposition(
            "ASI-1", "resolve", state_dir=self.state_dir, recorded_at=LATER_TIMESTAMP
        )

        self.assertNotEqual(before, self.read().catalog.digest)

    def test_a_new_issue_changes_the_digest(self) -> None:
        self.publish(_publication())
        before = self.read().catalog.digest

        self.open_two_issues()

        self.assertNotEqual(before, self.read().catalog.digest)

    def test_a_binding_changes_the_digest(self) -> None:
        # A guard-opened issue starts unnamed, so binding its key is the one
        # remaining way identity moves without an issue being opened, and a
        # decision reviewed before the key existed was reviewed against an issue
        # nothing durable could name.
        ledger.append_issue_observation(
            assurance_models_inbox.IssueObservation(
                run_id=RUN_ID, finding=_finding(), observed_at=TIMESTAMP
            ),
            state_dir=self.state_dir,
            recorded_at=TIMESTAMP,
        )
        before = self.read().catalog.digest

        self.bind("ASI-1", "ASI-1")

        self.assertNotEqual(before, self.read().catalog.digest)

    def test_an_empty_catalog_still_has_a_digest(self) -> None:
        self.assertTrue(self.read().catalog.digest)

    def test_one_projection_builds_one_catalog(self) -> None:
        self.publish(_publication())
        projected = self.read()
        self.assertIs(projected.catalog, projected.catalog)

    def test_the_catalog_is_derived_and_never_part_of_projection_identity(
        self,
    ) -> None:
        self.build_every_kind()
        first = self.read()
        self.assertEqual(1, len(first.catalog.entries))
        self.assertEqual(first, self.read())
