"""Fingerprint fail-closed and typechange diff evidence."""

from __future__ import annotations

import subprocess
from unittest import mock

from agent_session_loop import (
    review_guard,
    review_guard_git,
)
from tests.review_fingerprint_base import ReviewFingerprintBase

ASL_TEST_LANE = "integration"


class ReviewFingerprintTypechangeEvidenceTests(ReviewFingerprintBase):
    """Fingerprint fail-closed and typechange diff evidence."""

    def test_a_named_path_git_renders_no_patch_for_fails_closed(self) -> None:
        self._write("README.md", "mutated\n")
        real_run_git_bytes = review_guard_git._run_git_bytes

        def fake_run_git_bytes(cwd, args):
            result = real_run_git_bytes(cwd, args)
            if tuple(args[:3]) == ("diff", "HEAD", "--patch-with-raw"):
                # Keep the raw entry that names the path; drop its patch.
                raw, _, _patch = result.stdout.partition(b"\0\0")
                return subprocess.CompletedProcess(
                    args=result.args, returncode=0, stdout=raw + b"\0\0", stderr=b""
                )
            return result

        with mock.patch.object(review_guard_git, "_run_git_bytes", fake_run_git_bytes):
            fingerprint = self._fingerprint()

        # A named path with no patch carries no content, so pairing short would
        # make any two of its contents compare equal.
        detail = review_guard._review_guard_unavailable_detail(fingerprint)
        self.assertIsNotNone(detail)
        self.assertEqual("tracked-patch-missing", detail["reason"])
        self.assertNotIn("tracked_patches", fingerprint)

    def test_a_raw_entry_without_its_fields_fails_closed(self) -> None:
        self._write("README.md", "mutated\n")
        real_run_git_bytes = review_guard_git._run_git_bytes

        def fake_run_git_bytes(cwd, args):
            result = real_run_git_bytes(cwd, args)
            if tuple(args[:3]) == ("diff", "HEAD", "--patch-with-raw"):
                return subprocess.CompletedProcess(
                    args=result.args,
                    returncode=0,
                    stdout=b":100644 M\0README.md\0" + result.stdout,
                    stderr=b"",
                )
            return result

        with mock.patch.object(review_guard_git, "_run_git_bytes", fake_run_git_bytes):
            fingerprint = self._fingerprint()

        detail = review_guard._review_guard_unavailable_detail(fingerprint)
        self.assertIsNotNone(detail)
        self.assertEqual("diff-raw-malformed", detail["reason"])
        self.assertNotIn("tracked_patches", fingerprint)

    def test_a_typechanged_path_pairs_both_of_its_patches(self) -> None:
        before = self._fingerprint()

        (self.repo_root / "README.md").unlink()
        (self.repo_root / "README.md").symlink_to("target-a")
        after = self._fingerprint()

        # Git cannot express a change of type as one patch, so it renders the
        # old type's deletion and the new type's creation as two sections for
        # the one name entry every other status claims exactly one of.
        self.assertEqual(
            2, self._git("diff", "HEAD", "--", "README.md").count("diff --git ")
        )
        self.assertIsNone(review_guard._review_guard_unavailable_detail(after))
        self.assertEqual(["README.md"], after["tracked_changed"])
        self.assertEqual(
            ["README.md"], [entry[0] for entry in after["tracked_patches"]]
        )
        self.assertEqual(
            ["README.md"],
            review_guard._review_guard_changed_paths(before, after)["tracked"],
        )

    def test_a_staged_typechange_pairs_both_of_its_patches(self) -> None:
        before = self._fingerprint()

        (self.repo_root / "README.md").unlink()
        (self.repo_root / "README.md").symlink_to("target-a")
        self._stage("README.md")
        after = self._fingerprint()

        self.assertEqual(
            2,
            self._git("diff", "--cached", "HEAD", "--", "README.md").count(
                "diff --git "
            ),
        )
        self.assertIsNone(review_guard._review_guard_unavailable_detail(after))
        self.assertEqual(["README.md"], after["index_changed"])
        self.assertEqual(["README.md"], [entry[0] for entry in after["index_patches"]])
        self.assertEqual(
            ["README.md"],
            review_guard._review_guard_changed_paths(before, after)["tracked"],
        )

    def test_a_typechange_does_not_misattribute_later_patches(self) -> None:
        self._write("a.txt", "one\n")
        self._write("b.txt", "one\n")
        self._commit_all("add two files")

        (self.repo_root / "a.txt").unlink()
        (self.repo_root / "a.txt").symlink_to("target")
        before = self._fingerprint()

        self._write("b.txt", "two\n")
        after = self._fingerprint()

        # Consuming one section for the typechange would have paired `b.txt`
        # with the second half of `a.txt`'s patch, so its own mutation would
        # not have moved its hash.
        self.assertEqual(["a.txt", "b.txt"], after["tracked_changed"])
        self.assertEqual(
            ["a.txt", "b.txt"],
            [entry[0] for entry in after["tracked_patches"]],
        )
        self.assertEqual(
            ["b.txt"],
            review_guard._review_guard_changed_paths(before, after)["tracked"],
        )
