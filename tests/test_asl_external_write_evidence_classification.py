"""Classification and unclassified-lane tests for `external_write_evidence`."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from agent_session_loop import (
    external_write_evidence,
    external_write_evidence_digests,
    repository_intent,
    workspaces,
)

ASL_TEST_PORTABLE = True


def _resolved(
    path: Path | None,
    *,
    git_root: Path | None = None,
    exemption: str | None = None,
    value: str | None = None,
) -> repository_intent.ResolvedCandidate:
    return repository_intent.ResolvedCandidate(
        candidate=repository_intent.IntentCandidate(
            value=value if value is not None else str(path),
            surface="absolute-path",
        ),
        resolved=path,
        git_root=git_root,
        exemption=exemption,
    )


class ClassificationPrecedenceTests(unittest.TestCase):
    """The precedence in `_classify_external_path`, one rung at a time."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.workspace_root = self.root / "workspace"
        self.repo_root = self.workspace_root / "repo"
        self.repo_root.mkdir(parents=True)
        self.plan_dir = self.root / "plan"
        self.plan_dir.mkdir()

    def _classify(
        self,
        resolved: repository_intent.ResolvedCandidate,
        **overrides: Any,
    ) -> str:
        options: dict[str, Any] = {
            "control_plane_roots": (self.plan_dir,),
            "repository_roots": (self.repo_root,),
            "workspace_root": self.workspace_root,
            "ephemeral_roots": (),
        }
        options.update(overrides)
        return external_write_evidence._classify_external_path(resolved, **options)

    def test_an_unresolved_candidate_is_never_classified_further(self) -> None:
        self.assertEqual(
            "unresolved", self._classify(_resolved(None, value="~/somewhere"))
        )
        self.assertEqual(
            "unresolved",
            self._classify(
                _resolved(self.repo_root / "README.md", exemption="unresolved")
            ),
        )

    def test_the_control_plane_outranks_a_repository_containing_it(self) -> None:
        nested = self.repo_root / "plan"

        self.assertEqual(
            "control-plane",
            self._classify(
                _resolved(nested / "manifest.md", git_root=self.repo_root),
                control_plane_roots=(nested,),
            ),
        )

    def test_a_repository_is_registered_or_it_is_not(self) -> None:
        elsewhere = self.root / "elsewhere"

        self.assertEqual(
            "workspace-repository",
            self._classify(
                _resolved(self.repo_root / "README.md", git_root=self.repo_root)
            ),
        )
        self.assertEqual(
            "unregistered-repository",
            self._classify(_resolved(elsewhere / "README.md", git_root=elsewhere)),
        )

    def test_naming_an_ancestor_of_the_workspace_is_not_writing_into_it(
        self,
    ) -> None:
        self.assertEqual(
            "workspace-unregistered-path", self._classify(_resolved(self.root))
        )

    def test_a_scratch_file_inside_the_guarded_tree_is_recorded_not_fatal(
        self,
    ) -> None:
        self.assertEqual(
            "workspace-unregistered-path",
            self._classify(_resolved(self.workspace_root / "notes.md")),
        )

    def test_a_temporary_directory_is_matched_after_every_other_authority(
        self,
    ) -> None:
        # Under test the whole taxonomy lives inside TMPDIR. An early match
        # would collapse it into one bucket, which is equally true of an
        # operator who keeps a checkout there.
        self.assertEqual(
            "workspace-repository",
            self._classify(
                _resolved(self.repo_root / "README.md", git_root=self.repo_root),
                ephemeral_roots=(self.root,),
            ),
        )
        self.assertEqual(
            "ephemeral-path",
            self._classify(
                _resolved(self.root / "scratch.txt"), ephemeral_roots=(self.root,)
            ),
        )

    def test_a_path_no_authority_claims_is_unclassified(self) -> None:
        self.assertEqual(
            external_write_evidence.EXTERNAL_WRITE_UNCLASSIFIED,
            self._classify(_resolved(self.root / "audit-store" / "inbox.jsonl")),
        )


class UnclassifiedLaneTests(unittest.TestCase):
    """What reaches the guard's fail-closed lane, and what is only counted."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.workspace_root = self.root / "workspace"
        self.workspace_root.mkdir()
        self.plan_dir = self.root / "plan"
        self.plan_dir.mkdir()
        self.foreign_store = self.root / "audit-store"
        self.foreign_store.mkdir()
        self.foreign_record = self.foreign_store / "inbox.jsonl"
        self.foreign_record.write_text("{}\n", encoding="utf-8")
        self.artifact = self.root / "last-message.txt"

    def _canonical(self, path: Path) -> str:
        return str(workspaces.canonicalize_filesystem_path(path))

    def _evidence(self, text: str, **overrides: Any) -> dict[str, Any]:
        self.artifact.write_text(text, encoding="utf-8")
        options: dict[str, Any] = {
            "artifact_paths": (self.artifact,),
            "root": self.workspace_root,
            "workspace_root": self.workspace_root,
            "repository_roots": (),
            "control_plane_roots": (self.plan_dir,),
            "provenance_roots": (),
            "digests_before": {},
            "turn_started_ns": None,
            "ephemeral_roots": (),
        }
        options.update(overrides)
        return external_write_evidence._external_write_evidence(**options)

    def test_a_write_that_landed_during_the_turn_reaches_the_lane(self) -> None:
        started = time.time_ns()
        os.utime(self.foreign_record, ns=(started + 10**9, started + 10**9))

        evidence = self._evidence(
            f"Recorded a disposition in {self.foreign_record}.\n",
            turn_started_ns=started,
        )
        unavailable = external_write_evidence._external_write_unavailable(evidence)

        self.assertEqual(
            external_write_evidence.EXTERNAL_WRITE_UNCLASSIFIED_REASON,
            unavailable[self._canonical(self.foreign_record)]["reason"],
        )

    def test_plan_source_requires_write_authority_even_when_unmentioned(self) -> None:
        before = external_write_evidence_digests._capture_external_write_digests(
            (self.foreign_record,)
        )
        self.foreign_record.write_text("modified")
        evidence = self._evidence(
            "done", provenance_roots=(self.foreign_record,), digests_before=before
        )
        record = evidence["unclassified"][str(self.foreign_record)]
        self.assertNotEqual(record["before"], record["after"])
        approved = self._evidence(
            f"Updated `{self.foreign_record}`",
            provenance_roots=(self.foreign_record,),
            authorized_roots=(self.foreign_store,),
            digests_before=before,
        )
        self.assertFalse(approved["unclassified"])
        self.assertIn(str(self.foreign_record), approved["authorized"])

    def test_explicit_data_root_records_writes_but_does_not_authorize_siblings(
        self,
    ) -> None:
        sibling = self.root / "audit-store-other"
        sibling.mkdir()
        other = sibling / "record.json"
        other.write_text("{}")
        before = external_write_evidence_digests._capture_external_write_digests(
            (self.foreign_store,)
        )
        self.foreign_record.write_text('{"changed":true}')
        evidence = self._evidence(
            f"Wrote `{self.foreign_record}` and `{other}`.",
            authorized_roots=(self.foreign_store,),
            digests_before=before,
        )
        record = evidence["authorized"][str(self.foreign_record)]
        self.assertNotEqual(record["before"], record["after"])
        self.assertEqual(
            "authorized-external-data", evidence["paths"][str(self.foreign_record)]
        )
        self.assertNotIn(str(self.foreign_record), evidence["control_plane"])
        self.assertEqual({str(other)}, set(evidence["unclassified"]))

    def test_symlink_beneath_authorized_root_cannot_escape(self) -> None:
        outside = self.root / "outside.json"
        outside.write_text("{}")
        link = self.foreign_store / "escape.json"
        link.symlink_to(outside)
        evidence = self._evidence(
            f"Wrote `{link}`.", authorized_roots=(self.foreign_store,)
        )
        self.assertIn(str(outside), evidence["unclassified"])

    def test_redirecting_the_authorized_root_fails_closed(self) -> None:
        approved = self.root / "approved"
        approved.mkdir()
        before = external_write_evidence_digests._capture_external_write_digests(
            (approved,)
        )
        approved.rmdir()
        approved.symlink_to(self.foreign_store, target_is_directory=True)
        evidence = self._evidence(
            "No paths mentioned.", authorized_roots=(approved,), digests_before=before
        )
        self.assertEqual(
            "external-write-root-unavailable",
            evidence["unclassified"][str(approved)]["reason"],
        )

    def test_authorization_does_not_replace_repository_classification(self) -> None:
        result = external_write_evidence._classify_external_path(
            _resolved(self.foreign_record, git_root=self.foreign_store),
            control_plane_roots=(),
            repository_roots=(self.foreign_store,),
            workspace_root=self.workspace_root,
            ephemeral_roots=(),
            authorized_roots=(self.foreign_store,),
        )
        self.assertEqual("workspace-repository", result)

    def test_a_path_named_but_not_written_this_turn_is_counted_not_charged(
        self,
    ) -> None:
        started = time.time_ns()
        os.utime(self.foreign_record, ns=(started - 10**9, started - 10**9))

        evidence = self._evidence(
            f"Read {self.foreign_record} for context.\n", turn_started_ns=started
        )

        self.assertEqual(1, evidence["classified"]["unclassified"])
        self.assertEqual({}, evidence["unclassified"])
        self.assertEqual(
            {}, external_write_evidence._external_write_unavailable(evidence)
        )
        # ASI-120: the count is explained by name rather than left as a tally
        # the guard passed over in silence.
        unwritten = evidence["unclassified_unwritten"]
        self.assertEqual([self._canonical(self.foreign_record)], list(unwritten))
        self.assertEqual(
            external_write_evidence.EXTERNAL_WRITE_UNCLASSIFIED_UNWRITTEN_REASON,
            unwritten[self._canonical(self.foreign_record)]["reason"],
        )

    def test_a_charged_write_is_not_also_reported_as_unwritten(self) -> None:
        started = time.time_ns()
        os.utime(self.foreign_record, ns=(started + 10**9, started + 10**9))

        evidence = self._evidence(
            f"Recorded a disposition in {self.foreign_record}.\n",
            turn_started_ns=started,
        )

        self.assertEqual(1, evidence["classified"]["unclassified"])
        self.assertEqual(
            [self._canonical(self.foreign_record)], list(evidence["unclassified"])
        )
        self.assertEqual({}, evidence["unclassified_unwritten"])
        self.assertEqual(0, evidence["unclassified_unwritten_omitted"])

    def test_a_control_plane_root_the_turn_never_named_is_still_compared(
        self,
    ) -> None:
        digests_before = (
            external_write_evidence_digests._capture_external_write_digests(
                (self.plan_dir,)
            )
        )
        (self.plan_dir / "session-1.md").write_text("# one\n", encoding="utf-8")

        evidence = self._evidence(
            "Nothing worth naming happened.\n", digests_before=digests_before
        )

        self.assertEqual({}, evidence["paths"])
        self.assertIn(self._canonical(self.plan_dir), evidence["control_plane_mutated"])
        self.assertEqual(
            "control-plane-root",
            evidence["control_plane"][self._canonical(self.plan_dir)]["surface"],
        )

    def test_an_unreadable_artifact_names_no_path(self) -> None:
        evidence = self._evidence(
            "ignored\n", artifact_paths=(self.root / "absent.txt",)
        )

        self.assertEqual({}, evidence["paths"])
        self.assertEqual({}, evidence["unclassified"])

    def test_a_non_utf8_artifact_still_names_its_paths(self) -> None:
        started = time.time_ns()
        os.utime(self.foreign_record, ns=(started + 10**9, started + 10**9))
        raw_artifact = self.root / "raw-message.txt"
        raw_artifact.write_bytes(
            b"\xff\xfe Recorded a disposition in "
            + str(self.foreign_record).encode("utf-8")
            + b".\n"
        )

        evidence = self._evidence(
            "unused\n", artifact_paths=(raw_artifact,), turn_started_ns=started
        )

        self.assertIn(self._canonical(self.foreign_record), evidence["unclassified"])

    def test_the_counts_cover_the_whole_vocabulary(self) -> None:
        evidence = self._evidence(f"Wrote {self.foreign_record}.\n")

        self.assertEqual(
            sorted(external_write_evidence.EXTERNAL_WRITE_CLASSES),
            sorted(evidence["classified"]),
        )
        self.assertEqual(len(evidence["paths"]), sum(evidence["classified"].values()))

    def test_a_non_mapping_unclassified_block_projects_to_nothing(self) -> None:
        self.assertEqual({}, external_write_evidence._external_write_unavailable({}))
        self.assertEqual(
            {},
            external_write_evidence._external_write_unavailable(
                {"unclassified": ["not-a-mapping"]}
            ),
        )


if __name__ == "__main__":
    unittest.main()
