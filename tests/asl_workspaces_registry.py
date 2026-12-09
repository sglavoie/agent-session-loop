"""Repository registry and manifest tests."""

from __future__ import annotations

import unittest

from agent_session_loop import (
    authoring_manifest,
    plans_registry,
    workspaces,
)
from tests.support import (
    DEFAULT_MULTI_REPO_SPECS,
)

from .asl_workspaces_support import make_registry
from .support_base import load_section_tests


class RepositoryRegistryTests(unittest.TestCase):
    def test_port_bearing_registry_round_trips_through_manifest(self) -> None:
        registry = make_registry(
            (("SVC", "svc", "ssh://git@code.internal:2222/org/svc.git"),)
        )
        manifest = (
            "# Manifest\n\n## Repositories\n\n"
            + authoring_manifest.render_repository_registry_table(registry)
        )

        parsed = plans_registry.parse_repository_registry_manifest(manifest)

        self.assertIsNotNone(parsed)
        self.assertEqual(registry.digest, parsed.digest)
        self.assertEqual("code.internal:2222/org/svc", parsed.get("SVC").origin)

    def test_repositories_heading_quoted_inside_a_longer_fence_is_not_a_section(
        self,
    ) -> None:
        # A shorter inner fence used to close the quoting ```` block, so the
        # quoted heading read as a second, duplicate registry section.
        registry = make_registry(
            (("SVC", "svc", "ssh://git@code.internal:2222/org/svc.git"),)
        )
        manifest = (
            "# Manifest\n\n## Repositories\n\n"
            + authoring_manifest.render_repository_registry_table(registry)
            + "\n## Notes\n\n````markdown\n```\n## Repositories\n````\n"
        )

        parsed = plans_registry.parse_repository_registry_manifest(manifest)

        self.assertIsNotNone(parsed)
        self.assertEqual(registry.digest, parsed.digest)

    def test_registry_preserves_order_exact_lookup_and_stable_digest(self) -> None:
        registry = make_registry()
        self.assertEqual(("SVC", "OAK", "OWL", "Kiln"), registry.aliases)
        self.assertEqual("tundra_OAK", registry.get("OAK").path)
        with self.assertRaisesRegex(workspaces.WorkspaceError, "unknown"):
            registry.get("oak")
        self.assertRegex(registry.digest, r"^[0-9a-f]{64}$")
        self.assertEqual(registry.digest, make_registry().digest)

        reordered = make_registry(tuple(reversed(DEFAULT_MULTI_REPO_SPECS)))
        self.assertNotEqual(registry.digest, reordered.digest)

    def test_registry_digest_uses_canonical_origin_identity(self) -> None:
        ssh = make_registry((DEFAULT_MULTI_REPO_SPECS[0],))
        https = make_registry((("SVC", "tundra_svc", "https://github.com/tundra/SVC"),))
        self.assertEqual(ssh.digest, https.digest)

    def test_registry_rejects_case_collisions_duplicates_and_overlap(self) -> None:
        cases = (
            (
                ("SVC", "one", "git@github.com:org/one.git"),
                ("svc", "two", "git@github.com:org/two.git"),
            ),
            (
                ("One", "shared", "git@github.com:org/one.git"),
                ("Two", "shared", "git@github.com:org/two.git"),
            ),
            (
                ("One", "group", "git@github.com:org/one.git"),
                ("Two", "group/two", "git@github.com:org/two.git"),
            ),
        )
        for specs in cases:
            with (
                self.subTest(specs=specs),
                self.assertRaises(workspaces.WorkspaceError),
            ):
                make_registry(specs)


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load only test cases defined in this focused section."""
    return load_section_tests(loader, __name__)


if __name__ == "__main__":
    unittest.main()
