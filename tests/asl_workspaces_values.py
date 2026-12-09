"""Repository value model and origin normalization tests."""

from __future__ import annotations

import dataclasses
import unittest

from agent_session_loop import (
    workspaces,
)

from .support_base import load_section_tests


class RepositoryValueTests(unittest.TestCase):
    def test_alias_validation_is_exact_and_models_are_immutable(self) -> None:
        repository = workspaces.Repository(
            alias="SVC_2",
            path="./services//svc/",
            origin="git@GitHub.com:tundra/SVC.git",
        )
        self.assertEqual("SVC_2", repository.alias)
        self.assertEqual("services/svc", repository.path)
        self.assertEqual("github.com/tundra/SVC", repository.origin)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            repository.alias = "changed"  # type: ignore[misc]

        for invalid in ("", "2SDR", "SD R", "svc.", " svc"):
            with (
                self.subTest(alias=invalid),
                self.assertRaises(workspaces.WorkspaceError),
            ):
                workspaces.validate_repository_alias(invalid)

    def test_relative_path_normalization_rejects_unsafe_forms(self) -> None:
        self.assertEqual(
            "group/repo", workspaces.normalize_repository_path("./group//repo/")
        )
        for invalid in (
            "",
            ".",
            "../repo",
            "repo/../other",
            "/repo",
            "C:\\repo",
            "repo\\nested",
            "repo\x00nested",
            "group/repo\nother",
            "group/a|b",
        ):
            with (
                self.subTest(path=invalid),
                self.assertRaises(workspaces.WorkspaceError),
            ):
                workspaces.normalize_repository_path(invalid)

    def test_origin_identity_ignores_transport_credentials_and_dot_git(self) -> None:
        origins = (
            "git@github.com:tundra/SVC.git",
            "ssh://git@github.com/tundra/SVC.git",
            "https://token:secret@GITHUB.COM/tundra/SVC.git",
            "git://github.com/tundra/SVC",
        )
        identities = {workspaces.canonicalize_origin(origin) for origin in origins}
        self.assertEqual({"github.com/tundra/SVC"}, identities)
        self.assertTrue(workspaces.origins_equal(origins[0], origins[2]))
        identity = workspaces.canonicalize_origin(origins[2])
        self.assertNotIn("token", identity)
        self.assertNotIn("secret", identity)

    def test_origin_identity_is_idempotent_with_non_default_ports(self) -> None:
        expected = {
            "ssh://git@code.internal:2222/tundra/SVC.git": (
                "code.internal:2222/tundra/SVC"
            ),
            "https://host:8443/a/b.git": "host:8443/a/b",
            "git@github.com:t/SVC.git": "github.com/t/SVC",
            "ssh://git@host/a/b.git": "host/a/b",
        }
        for origin, identity in expected.items():
            with self.subTest(origin=origin):
                self.assertEqual(identity, workspaces.canonicalize_origin(origin))
                self.assertEqual(identity, workspaces.canonicalize_origin(identity))

    def test_origin_identity_quotes_markdown_metacharacters_idempotently(self) -> None:
        identity = workspaces.canonicalize_origin(
            "ssh://git@github.com/tundra/a@b/pipe|name.git"
        )

        self.assertEqual(
            "github.com/tundra/a%40b/pipe%7Cname",
            identity,
        )
        self.assertEqual(identity, workspaces.canonicalize_origin(identity))
        self.assertNotIn("|", identity)
        with self.assertRaisesRegex(
            workspaces.WorkspaceError, "Markdown table delimiters"
        ):
            workspaces.canonicalize_declared_origin(
                "https://github.com/tundra/pipe|name.git"
            )

    def test_userless_scp_numeric_path_is_not_treated_as_a_port(self) -> None:
        user_bearing = "git@github.com:22/tundra/SVC.git"
        userless = "github.com:22/tundra/SVC.git"

        self.assertEqual(
            "github.com/22/tundra/SVC",
            workspaces.canonicalize_origin(userless),
        )
        self.assertTrue(workspaces.origins_equal(user_bearing, userless))
        self.assertEqual(
            "github.com/22/tundra/SVC",
            workspaces.canonicalize_declared_origin("github.com:22/tundra/SVC"),
        )
        self.assertTrue(
            workspaces.origins_equal(
                "git@github.com:22/tundra/SVC",
                "github.com:22/tundra/SVC",
            )
        )
        self.assertEqual(
            "code.internal:2222/tundra/SVC",
            workspaces.canonicalize_origin("code.internal:2222/tundra/SVC"),
        )

    def test_origin_rejects_local_traversing_and_unsupported_values(self) -> None:
        for invalid in (
            "../repo",
            "file:///tmp/repo",
            "https://github.com/org/../repo.git",
            "https://github.com",
            "C:\\repo",
            "C:/repo",
        ):
            with (
                self.subTest(origin=invalid),
                self.assertRaises(workspaces.WorkspaceError),
            ):
                workspaces.canonicalize_origin(invalid)

        with self.assertRaisesRegex(workspaces.WorkspaceError, "absolute Git URL"):
            workspaces.canonicalize_declared_origin("github.com/org/repo")


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load only test cases defined in this focused section."""
    return load_section_tests(loader, __name__)


if __name__ == "__main__":
    unittest.main()
