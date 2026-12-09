"""Candidate matching tests for the issue catalog."""

from __future__ import annotations

from agent_session_loop import (
    assurance_models_findings,
    assurance_models_primitives,
)
from agent_session_loop import assurance_projection as projection
from tests.support_asl_assurance_projection import (
    ProjectionTestCase,
    _finding,
    _publication,
)


class CandidateMatchTests(ProjectionTestCase):
    """Matching proposes; it never decides. Near neighbours stay separate."""

    def test_an_exact_fingerprint_is_a_match_rather_than_a_candidate(self) -> None:
        self.publish(_publication())

        catalog = self.read().catalog

        self.assertEqual("ASI-1", catalog.issue_for_fingerprint(_finding().fingerprint))
        self.assertEqual((), catalog.candidates(_finding()))

    def test_a_renamed_component_leaves_the_invariant_as_a_candidate(self) -> None:
        self.publish(_publication())
        renamed = _finding(
            component="agent_session_loop/state.py", summary="The clamp never fired."
        )

        self.assertNotEqual(_finding().fingerprint, renamed.fingerprint)
        self.assertEqual(
            (
                projection.IdentityCandidate(
                    issue_id="ASI-1", reasons=(projection.MATCH_INVARIANT,)
                ),
            ),
            self.read().catalog.candidates(renamed),
        )

    def test_a_renamed_invariant_in_one_file_is_a_localization_candidate(self) -> None:
        self.publish(
            _publication(
                findings=(_finding(localization=("agent_session_loop/runner.py:12",)),)
            )
        )
        renamed = _finding(
            invariant_key="retry.budget-clamped",
            localization=("agent_session_loop/runner.py:409",),
            summary="Nothing alike here.",
        )

        self.assertEqual(
            (
                projection.IdentityCandidate(
                    issue_id="ASI-1", reasons=(projection.MATCH_LOCALIZATION,)
                ),
            ),
            self.read().catalog.candidates(renamed),
        )

    def test_a_shared_file_alone_is_not_enough_to_be_a_candidate(self) -> None:
        self.publish(
            _publication(
                findings=(
                    _finding(
                        category="hygiene",
                        component="scripts/format.sh",
                        invariant_key="format.clean",
                        localization=("agent_session_loop/runner.py:99",),
                        summary="Formatting drifted.",
                    ),
                )
            )
        )
        elsewhere = _finding(
            localization=("agent_session_loop/runner.py:409",),
            summary="Nothing alike here.",
        )

        self.assertEqual(
            ("ASI-1",),
            self.read().catalog.issues_localized_at("agent_session_loop/runner.py"),
        )
        self.assertEqual((), self.read().catalog.candidates(elsewhere))

    def test_a_reworded_summary_at_the_threshold_is_a_candidate(self) -> None:
        self.publish(_publication())
        reworded = _finding(
            invariant_key="scope.no-escape",
            summary="The budget was exhausted after a retry.",
        )

        (candidate,) = self.read().catalog.candidates(reworded)

        self.assertEqual("ASI-1", candidate.issue_id)
        self.assertEqual((projection.MATCH_SUMMARY,), candidate.reasons)
        self.assertAlmostEqual(0.80, candidate.similarity)

    def test_a_summary_below_the_threshold_is_not_a_candidate(self) -> None:
        self.publish(_publication())
        distant = _finding(
            invariant_key="scope.no-escape", summary="The retry budget looked wrong."
        )

        catalog = self.read().catalog

        # Shared vocabulary, different subject: two of seven tokens overlap.
        self.assertEqual(
            ("ASI-1",),
            catalog.issues_sharing_summary_tokens(
                assurance_models_findings.normalize_summary_tokens(distant.summary)
            ),
        )
        self.assertEqual((), catalog.candidates(distant))

    def test_near_neighbours_in_one_file_are_never_matched_to_each_other(self) -> None:
        retry = _finding(localization=("agent_session_loop/runner.py:8129",))
        scope = _finding(
            category="scope",
            component="agent_session_loop/write_scope.py",
            invariant_key="scope.no-escape",
            localization=("agent_session_loop/runner.py:8140",),
            summary="A write landed outside the declared scope.",
        )
        result = self.publish(_publication(findings=(retry, scope)))
        self.assertEqual(("ASI-1", "ASI-2"), result.issue_ids)

        catalog = self.read().catalog

        self.assertEqual((), catalog.candidates(retry))
        self.assertEqual((), catalog.candidates(scope))

    def test_a_candidate_is_never_the_issue_the_fingerprint_already_names(self) -> None:
        self.publish(
            _publication(
                findings=(
                    _finding(),
                    _finding(component="agent_session_loop/state.py"),
                )
            )
        )

        candidates = self.read().catalog.candidates(_finding())

        self.assertEqual(["ASI-2"], [item.issue_id for item in candidates])
        self.assertEqual(
            (projection.MATCH_INVARIANT, projection.MATCH_SUMMARY),
            candidates[0].reasons,
        )

    def test_corroborated_candidates_rank_ahead_of_single_reason_ones(self) -> None:
        self.publish(
            _publication(
                findings=(
                    _finding(
                        invariant_key="retry.budget-clamped",
                        summary="The clamp never fired.",
                    ),
                    _finding(
                        component="agent_session_loop/state.py",
                        localization=("agent_session_loop/state.py:20",),
                    ),
                    _finding(
                        invariant_key="scope.no-escape",
                        summary="A retry ran after the budget was exhausted again.",
                    ),
                )
            )
        )
        query = _finding(
            component="agent_session_loop/mailbox.py",
            localization=("agent_session_loop/state.py:44",),
        )

        candidates = self.read().catalog.candidates(query)

        self.assertEqual(["ASI-2", "ASI-3"], [item.issue_id for item in candidates])
        self.assertEqual(
            (
                projection.MATCH_INVARIANT,
                projection.MATCH_LOCALIZATION,
                projection.MATCH_SUMMARY,
            ),
            candidates[0].reasons,
        )
        self.assertEqual((projection.MATCH_SUMMARY,), candidates[1].reasons)

    def test_the_candidate_list_is_bounded(self) -> None:
        self.publish(
            _publication(
                findings=tuple(
                    _finding(component=f"agent_session_loop/module_{index}.py")
                    for index in range(projection.MAX_IDENTITY_CANDIDATES + 3)
                )
            )
        )
        query = _finding(component="agent_session_loop/runner.py")

        catalog = self.read().catalog

        self.assertEqual(
            projection.MAX_IDENTITY_CANDIDATES + 3,
            len(catalog.issues_with_invariant("retry.budget-respected")),
        )
        self.assertEqual(
            projection.MAX_IDENTITY_CANDIDATES, len(catalog.candidates(query))
        )
        self.assertEqual(2, len(catalog.candidates(query, limit=2)))

    def test_a_candidate_renders_the_fields_a_prompt_shows(self) -> None:
        candidate = projection.IdentityCandidate(
            issue_id="ASI-7",
            reasons=(projection.MATCH_INVARIANT, projection.MATCH_SUMMARY),
            similarity=0.8333333,
        )

        self.assertEqual(
            {
                "issue_id": "ASI-7",
                "reasons": ["invariant", "summary"],
                "similarity": 0.83,
            },
            candidate.to_dict(),
        )

    def test_two_findings_matching_one_issue_merge_into_one_candidate(self) -> None:
        left = projection.IdentityCandidate(
            issue_id="ASI-7", reasons=(projection.MATCH_INVARIANT,)
        )
        right = projection.IdentityCandidate(
            issue_id="ASI-7", reasons=(projection.MATCH_SUMMARY,), similarity=0.7
        )

        merged = left.merged(right)

        self.assertEqual(
            (projection.MATCH_INVARIANT, projection.MATCH_SUMMARY), merged.reasons
        )
        self.assertEqual(0.7, merged.similarity)
        with self.assertRaises(assurance_models_primitives.AssuranceError):
            left.merged(
                projection.IdentityCandidate(issue_id="ASI-8", reasons=("invariant",))
            )

    def test_an_empty_catalog_names_no_candidate(self) -> None:
        self.assertEqual((), self.read().catalog.candidates(_finding()))
