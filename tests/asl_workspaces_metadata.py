"""Workspace metadata compatibility tests."""

from __future__ import annotations

import argparse
import json
import tempfile
import unittest
from pathlib import Path

from agent_session_loop import (
    plans_content_hash,
    plans_errors,
    plans_metadata,
    run_inputs,
    run_prompts,
    verification_models,
    workspaces,
)
from tests.support import (
    DEFAULT_MULTI_REPO_SPECS,
    init_multi_repo_workspace,
    write_plan,
)

from .asl_workspaces_support import make_registry
from .support_base import load_section_tests


class WorkspaceMetadataTests(unittest.TestCase):
    def test_v3_round_trip_persists_only_the_workspace_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan_dir = root / "plan"
            workspace_root = root / "workspace"
            plan_dir.mkdir()
            workspace_root.mkdir()
            digest = make_registry().digest

            path = plans_metadata.save_workspace_plan_metadata(
                plan_dir,
                workspace_root / ".." / "workspace",
                digest,
            )
            metadata = plans_metadata.load_plan_metadata(plan_dir)

            self.assertEqual(
                plans_metadata.WorkspacePlanMetadata(
                    workspace_root=str(workspace_root.resolve()),
                    registry_digest=digest,
                ),
                metadata,
            )
            self.assertEqual(
                {
                    "registry_digest": digest,
                    "version": 3,
                    "workspace_root": str(workspace_root.resolve()),
                },
                json.loads(path.read_text(encoding="utf-8")),
            )

    def test_v2_loader_reads_the_binding_and_hashes_stay_stable(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan_dir = root / "plan"
            workspace_root = root / "workspace"
            write_plan(plan_dir, ("pending",))
            workspace_root.mkdir()
            content_before = plans_content_hash.plan_content_sha256(plan_dir)
            readiness_before = plans_content_hash.stable_readiness_sha256(plan_dir)

            metadata_path = plan_dir / plans_metadata.PLAN_METADATA_FILE_NAME
            metadata_path.write_text(
                json.dumps(
                    {
                        "version": 2,
                        "workspace_root": str(workspace_root.resolve()),
                        "registry_digest": make_registry().digest,
                    }
                ),
                encoding="utf-8",
            )

            metadata = plans_metadata.load_plan_metadata(plan_dir)
            self.assertIsInstance(metadata, plans_metadata.WorkspacePlanMetadata)
            assert isinstance(metadata, plans_metadata.WorkspacePlanMetadata)
            self.assertEqual(2, metadata.version)

            self.assertEqual(
                content_before, plans_content_hash.plan_content_sha256(plan_dir)
            )
            self.assertEqual(
                readiness_before, plans_content_hash.stable_readiness_sha256(plan_dir)
            )
            metadata_path.write_text(
                json.dumps(
                    {
                        "version": 2,
                        "workspace_root": str(plan_dir.resolve()),
                        "registry_digest": "not-a-digest",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(plans_errors.PlanError, "SHA-256"):
                plans_metadata.load_plan_metadata(plan_dir)

    def test_loader_refuses_a_non_integer_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plan_dir = Path(tmp) / "plan"
            plan_dir.mkdir()
            metadata_path = plan_dir / plans_metadata.PLAN_METADATA_FILE_NAME
            for version in ([2], {}, True):
                with self.subTest(version=version):
                    metadata_path.write_text(
                        json.dumps({"version": version, "cwd": "/tmp"}),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(
                        plans_errors.PlanError, "unsupported version"
                    ):
                        plans_metadata.load_plan_metadata(plan_dir)

    def test_v3_loader_accepts_and_discards_a_legacy_inventory_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan_dir = root / "plan"
            workspace_root = root / "workspace"
            plan_dir.mkdir()
            workspace_root.mkdir()
            metadata_path = plan_dir / plans_metadata.PLAN_METADATA_FILE_NAME

            def write(excludes: object) -> None:
                metadata_path.write_text(
                    json.dumps(
                        {
                            "version": plans_metadata.PLAN_METADATA_V3_SCHEMA_VERSION,
                            "workspace_root": str(workspace_root.resolve()),
                            "registry_digest": "0" * 64,
                            "workspace_inventory_excludes": excludes,
                        }
                    ),
                    encoding="utf-8",
                )

            write(["Library/Protected.dv"])
            self.assertEqual(
                plans_metadata.WorkspacePlanMetadata(
                    workspace_root=str(workspace_root.resolve()),
                    registry_digest="0" * 64,
                ),
                plans_metadata.load_plan_metadata(plan_dir),
            )

            write("Library/Protected.dv")
            with self.assertRaisesRegex(
                plans_errors.PlanError,
                "'workspace_inventory_excludes' must be a string array",
            ):
                plans_metadata.load_plan_metadata(plan_dir)

    def test_resume_binding_ignores_a_persisted_inventory_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace_root = Path(tmp) / "workspace"
            specs = DEFAULT_MULTI_REPO_SPECS[:2]
            init_multi_repo_workspace(workspace_root, specs)
            resolved = workspaces.resolve_workspace(
                workspace_root,
                make_registry(specs),
            )
            context = verification_models.VerificationContext.resolved_workspace(
                resolved
            )
            current_binding = run_prompts._workspace_payload_fields(context)
            self.assertNotIn("workspace_inventory_excludes", current_binding)

            run_inputs._validate_resume_workspace_binding(
                argparse.Namespace(
                    _resume_workspace_config={
                        **current_binding,
                        "workspace_inventory_excludes": ["Library/Protected.dv"],
                    }
                ),
                context,
            )

            with self.assertRaisesRegex(plans_errors.PlanError, "persisted run"):
                run_inputs._validate_resume_workspace_binding(
                    argparse.Namespace(
                        _resume_workspace_config={
                            **current_binding,
                            "registry_digest": "stale",
                        }
                    ),
                    context,
                )

    def test_v1_serializer_and_parser_remain_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan_dir = root / "plan"
            cwd = root / "repo"
            plan_dir.mkdir()
            cwd.mkdir()

            path = plans_metadata.save_plan_metadata(plan_dir, cwd)
            metadata = plans_metadata.load_plan_metadata(plan_dir)

            self.assertEqual(
                plans_metadata.PlanMetadata(cwd=str(cwd.resolve())), metadata
            )
            self.assertEqual(
                json.dumps(
                    {"cwd": str(cwd.resolve()), "version": 1},
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                path.read_text(encoding="utf-8"),
            )


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None
) -> unittest.TestSuite:
    """Load only test cases defined in this focused section."""
    return load_section_tests(loader, __name__)


if __name__ == "__main__":
    unittest.main()
