"""Boundary tests for `agent_session_loop.external_write_evidence`.

The behavioural coverage of this boundary lives in
`tests/test_asl_repository_evidence.py::ExternalWriteEvidenceTests`, which
drives the classifier through the legacy write guard and needs real Git
checkouts to do it. This module owns what that one cannot: the extraction
contract (runner-free, no alias left behind, writes nothing), and the parts of
the taxonomy that can be exercised without spawning a process -- which is what
keeps it in `PORTABLE_MODULES` and gives the Linux lane real coverage of a
guard that fails turns closed.
"""

from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    external_write_evidence,
    external_write_evidence_digests,
    repository_intent,
    runner,
    workspaces,
)
from tests.support import assert_no_runner_import, called_names

ASL_TEST_PORTABLE = True

#: The symbols this module took from the runner. The program's no-alias rule
#: says the runner keeps none of them behind, so a re-export added later to
#: rescue a stale patch target fails here rather than in review.
MOVED_SYMBOLS = (
    "EXTERNAL_WRITE_UNCLASSIFIED",
    "EXTERNAL_WRITE_UNCLASSIFIED_REASON",
    "EXTERNAL_WRITE_CLASSES",
    "_ephemeral_roots",
    "_classify_external_path",
    "_external_write_evidence",
    "_external_write_unavailable",
    "_turn_external_write_evidence",
)

#: The symbols that moved on to `external_write_evidence_digests`.
DIGEST_SYMBOLS = (
    "EXTERNAL_WRITE_DIGEST_MAX_BYTES",
    "EXTERNAL_WRITE_MANIFEST_MAX_ENTRIES",
    "_external_path_digest",
    "_external_control_plane_paths",
    "_capture_external_write_digests",
    "_control_plane_digest_roots",
    "_control_plane_shallow_digest_roots",
)

#: Every call that would outlive the process. This boundary observes and
#: reports; the guards that act on its verdict own the writes. A digest pass
#: that learned to write is a pass that mutates the very control plane it is
#: there to prove was untouched, so the assertion is a flat prohibition rather
#: than the per-function allowance the writing boundaries declare.
DURABLE_WRITE_NAMES = frozenset(
    {
        "append_event",
        "chmod",
        "mkdir",
        "rename",
        "replace",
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


class ExternalWriteEvidenceBoundaryTests(unittest.TestCase):
    """The module is runner-free, aliased nowhere, and writes nothing."""

    def setUp(self) -> None:
        source_path = Path(external_write_evidence.__file__ or "")
        self.tree = ast.parse(source_path.read_text(encoding="utf-8"))
        digests_path = Path(external_write_evidence_digests.__file__ or "")
        self.digests_tree = ast.parse(digests_path.read_text(encoding="utf-8"))

    def test_the_module_does_not_import_the_runner(self) -> None:
        assert_no_runner_import(self, external_write_evidence)
        assert_no_runner_import(self, external_write_evidence_digests)

    def test_the_runner_keeps_no_alias_for_the_moved_symbols(self) -> None:
        for name in MOVED_SYMBOLS:
            with self.subTest(name=name):
                self.assertFalse(hasattr(runner, name))
                self.assertTrue(hasattr(external_write_evidence, name))
        for name in DIGEST_SYMBOLS:
            with self.subTest(name=name):
                self.assertFalse(hasattr(runner, name))
                self.assertFalse(hasattr(external_write_evidence, name))
                self.assertTrue(hasattr(external_write_evidence_digests, name))

    def test_the_boundary_makes_no_durable_write_at_all(self) -> None:
        for tree in (self.tree, self.digests_tree):
            self.assertEqual(set(), called_names(tree) & DURABLE_WRITE_NAMES)

    def test_every_classification_the_classifier_returns_is_enumerated(
        self,
    ) -> None:
        # `EXTERNAL_WRITE_CLASSES` is what the evidence payload's `classified`
        # counts are keyed on, so a bucket the classifier can return but the
        # tuple omits would be counted into a `KeyError` at guard time.
        returned = {
            node.value.value
            for node in ast.walk(self.tree)
            if isinstance(node, ast.Return)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        }
        self.assertTrue(returned)
        self.assertEqual(
            set(), returned - set(external_write_evidence.EXTERNAL_WRITE_CLASSES)
        )


class EphemeralRootTests(unittest.TestCase):
    def test_standard_temp_roots_are_listed_with_other_tmpdir(self) -> None:
        # `tempfile.gettempdir` honours TMPDIR, which on macOS is the per-user
        # `/var/folders/.../T`; without explicit entries, `/tmp` and `/var/tmp`
        # would reach the classifier unclassified and fail scratch files closed.
        roots = external_write_evidence._ephemeral_roots()

        self.assertIn(workspaces.canonicalize_filesystem_path("/tmp"), roots)
        self.assertIn(workspaces.canonicalize_filesystem_path("/var/tmp"), roots)
        self.assertIn(
            workspaces.canonicalize_filesystem_path(tempfile.gettempdir()), roots
        )
        self.assertEqual(len(set(roots)), len(roots))

        var_tmp = workspaces.canonicalize_filesystem_path("/var/tmp")
        options = {
            "control_plane_roots": (),
            "repository_roots": (),
            "workspace_root": Path("/unrelated-workspace"),
            "ephemeral_roots": roots,
        }
        self.assertEqual(
            "ephemeral-path",
            external_write_evidence._classify_external_path(
                _resolved(var_tmp), **options
            ),
        )
        repository = var_tmp / "registered-repository"
        self.assertEqual(
            "workspace-repository",
            external_write_evidence._classify_external_path(
                _resolved(repository / "file", git_root=repository),
                **{**options, "repository_roots": (repository,)},
            ),
        )


class ExternalPathDigestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def test_an_absent_path_is_absent_rather_than_unavailable(self) -> None:
        self.assertEqual(
            {"present": False},
            external_write_evidence_digests._external_path_digest(self.root / "absent"),
        )

    def test_a_directory_digest_moves_when_a_child_is_appended_to(self) -> None:
        # The shape digest is the whole reason a control-plane root can be
        # digested at all: a store appended to changes its own size, which the
        # parent's entry listing carries even though the parent's mtime does
        # not move.
        store = self.root / "assurance-inbox.jsonl"
        store.write_text("{}\n", encoding="utf-8")
        before = external_write_evidence_digests._external_path_digest(self.root)

        with store.open("a", encoding="utf-8") as handle:
            handle.write('{"id": "asi-19"}\n')
        after = external_write_evidence_digests._external_path_digest(self.root)

        self.assertEqual("directory", before["kind"])
        self.assertNotEqual(before["sha256"], after["sha256"])
        self.assertFalse(after["truncated"])
        self.assertEqual(1, after["entry_count"])

    def test_a_directory_past_the_entry_cap_reports_truncated(self) -> None:
        cap = external_write_evidence_digests.EXTERNAL_WRITE_MANIFEST_MAX_ENTRIES
        crowded = self.root / "crowded"
        crowded.mkdir()
        for index in range(cap + 2):
            (crowded / f"{index:04d}.json").write_text("{}\n", encoding="utf-8")

        record = external_write_evidence_digests._external_path_digest(crowded)

        self.assertTrue(record["truncated"])
        self.assertEqual(cap + 2, record["entry_count"])

    def test_a_large_file_is_digested_by_size_and_mtime(self) -> None:
        transcript = self.root / "transcript.log"
        transcript.write_bytes(
            b"x" * (external_write_evidence_digests.EXTERNAL_WRITE_DIGEST_MAX_BYTES + 1)
        )

        record = external_write_evidence_digests._external_path_digest(transcript)

        self.assertEqual("file", record["kind"])
        self.assertTrue(record["truncated"])
        self.assertNotIn("sha256", record)

    def test_a_symlink_is_neither_followed_nor_hashed(self) -> None:
        target = self.root / "target.txt"
        target.write_text("payload\n", encoding="utf-8")
        link = self.root / "link.txt"
        link.symlink_to(target)

        record = external_write_evidence_digests._external_path_digest(link)

        self.assertEqual("other", record["kind"])
        self.assertNotIn("sha256", record)


class ControlPlanePathSetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.plan_dir = self.root / "plan"
        self.plan_dir.mkdir()
        (self.plan_dir / "manifest.md").write_text("# manifest\n", encoding="utf-8")
        self.state_root = self.root / "state"
        self.state_root.mkdir()
        self.sibling = self.state_root / "another-plans-state"
        self.sibling.mkdir()

    def _canonical(self, path: Path) -> Path:
        return workspaces.canonicalize_filesystem_path(path)

    def test_an_expanded_root_contributes_its_direct_entries(self) -> None:
        paths = external_write_evidence_digests._external_control_plane_paths(
            (self.plan_dir,)
        )

        self.assertIn(self._canonical(self.plan_dir), paths)
        self.assertIn(self._canonical(self.plan_dir / "manifest.md"), paths)

    def test_a_shallow_root_contributes_only_itself(self) -> None:
        paths = external_write_evidence_digests._external_control_plane_paths(
            (), shallow_roots=(self.state_root,)
        )

        self.assertEqual((self._canonical(self.state_root),), paths)

    def test_an_absent_root_is_still_digested_as_a_root(self) -> None:
        absent = self.root / "never-created"

        digests = external_write_evidence_digests._capture_external_write_digests(
            (absent,)
        )

        self.assertEqual({"present": False}, digests[str(self._canonical(absent))])

    def test_the_digest_roots_are_the_plan_state_and_run_directories(self) -> None:
        run_dir = self.root / "runs" / "20260903T000000Z-1"

        roots = external_write_evidence_digests._control_plane_digest_roots(
            self.plan_dir, str(self.state_root), run_dir=run_dir
        )

        self.assertEqual(self.plan_dir, roots[0])
        self.assertEqual(run_dir, roots[-1])
        self.assertEqual(3, len(roots))
        self.assertEqual(
            (self.state_root,),
            external_write_evidence_digests._control_plane_shallow_digest_roots(
                str(self.state_root)
            ),
        )
