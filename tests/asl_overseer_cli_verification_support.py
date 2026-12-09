"""Shared fixture for the overseer `verify` operation tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest import mock

from agent_session_loop import (
    events,
    plans_files,
    plans_registry,
    state,
    workspaces,
)
from tests.asl_overseer_cli_fleet import _OverseerCase
from tests.asl_overseer_cli_support import ACTION, REGISTERED_ORIGIN

from .support import write_multi_repo_plan


class VerificationOperationBase(_OverseerCase):
    """Registered-plan fixture and helpers for the `verify` tests."""

    def setUp(self) -> None:
        super().setUp()
        self.fleet.repository_root.mkdir(parents=True, exist_ok=True)
        self.declared = self.fleet.declare_checks(
            self.plan,
            {"type": "file_exists", "name": "marker", "path": "marker.txt"},
        )
        self.marker = self.fleet.repository_root / "marker.txt"
        #: The record of a run discovery observed with no registry, kept before
        #: `_register` overwrites it so a test can put a genuinely legacy
        #: observation back and read the same plan the other way.
        legacy_record = json.loads(self._record().read_text(encoding="utf-8"))
        # Real legacy runs publish none of these workspace fields. An arbitrary
        # registry digest with malformed declarations is not legacy provenance.
        for key in ("workspace_root", "registry_digest", "repositories"):
            legacy_record.pop(key, None)
        self.legacy_record = json.dumps(legacy_record)
        #: Every directory Git was asked about, so a test can show that an
        #: unpermitted repository was refused rather than merely not verified in.
        self.inspected: list[str] = []
        self._register("scripts")
        self.enterContext(self._answering_git())

    def _register(self, *aliases: str) -> None:
        """Make the plan a registered one whose record agrees with its manifest.

        The agreement is the point: same digest, same aliases, same resolved
        roots is what discovery persists for a registered run, and it is what
        the two drift tests then break from one side only.
        """
        self._write_manifest(*aliases)
        # Registered checks name their repository; the legacy fixture's check
        # has no alias and could not resolve under a registry at all.
        self.declared = self.fleet.declare_checks(
            self.plan,
            {
                "type": "file_exists",
                "name": "marker",
                "path": "marker.txt",
                "repo": "scripts",
            },
        )
        registry = plans_registry.read_repository_registry(self.plan)
        if registry is None:
            raise AssertionError("the manifest just written declares no registry")
        record_path = (
            state.plan_state_dir(self.plan, self.fleet.state_root)
            / events.STATE_FILE_NAME
        )
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["registry_digest"] = registry.digest
        record["repositories"] = [
            {
                "alias": repository.alias,
                "path": repository.path,
                "origin": repository.origin,
                "resolved_root": str(
                    plans_files.canonicalize_path(self.fleet.root / repository.path)
                ),
            }
            for repository in registry
        ]
        record_path.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")

    def _write_manifest(self, *aliases: str) -> None:
        """Declare exactly these repositories, and nothing else, in the plan."""
        for alias in aliases:
            (self.fleet.root / alias).mkdir(parents=True, exist_ok=True)
        write_multi_repo_plan(
            self.plan,
            ("pending",),
            specs=tuple(
                (alias, alias, REGISTERED_ORIGIN.format(alias=alias))
                for alias in aliases
            ),
        )

    def _drop_the_registry(self) -> None:
        """Make the plan legacy, contract included, the way one turn would.

        Both halves matter. Without the manifest the plan declares no registry;
        without the alias beside it the surviving check would be refused as
        unresolvable, and the refusal under test would never be reached.
        """
        self._drop_the_manifest()
        self.declared = self.fleet.declare_checks(
            self.plan,
            {"type": "file_exists", "name": "marker", "path": "marker.txt"},
        )

    def _drop_the_manifest(self) -> None:
        (self.plan / "manifest.md").unlink()

    def _forget_the_registry_observation(self) -> None:
        """Put back the record of a run discovery observed with no registry."""
        self._record().write_text(self.legacy_record, encoding="utf-8")

    def _record(self) -> Path:
        return (
            state.plan_state_dir(self.plan, self.fleet.state_root)
            / events.STATE_FILE_NAME
        )

    def _drop_the_registry_between_the_dispatcher_two_asks(self) -> None:
        asked: list[str] = []

        def drop(access: str) -> None:
            asked.append(access)
            # On the ask itself, not merely while its count stands: the content
            # ask that follows leaves the count at two, and a removal is not an
            # idempotent rewrite --- doing it twice raises rather than repeats.
            if access == ACTION and asked.count(ACTION) == 2:
                self._drop_the_registry()

        self.fleet.policy.on_ask = drop

    def _expand_between_the_dispatcher_two_asks(self) -> None:
        asked: list[str] = []

        def expand(access: str) -> None:
            asked.append(access)
            if asked.count(ACTION) == 2:
                self._write_manifest("scripts", "excluded")

        self.fleet.policy.on_ask = expand

    def _answering_git(self) -> Any:
        """Answer Git for the fixture's directories, recording every question.

        Resolving a registered workspace runs `git` in each declared repository,
        and nothing here is a checkout. Recording the questions is what lets a
        test say the unpermitted repository was never inspected, which is a
        stronger claim than saying no check ran inside it.
        """

        def git_stdout(root: Path, *args: str) -> str:
            self.inspected.append(str(root))
            if args[0] == "rev-parse":
                return str(root)
            return REGISTERED_ORIGIN.format(alias=root.name)

        return mock.patch.object(workspaces, "_git_stdout", git_stdout)

    def _assert_the_check_never_ran(self, detail: str) -> None:
        """No verdict was reached, and the marker proves one was available."""
        self.assertTrue(self.marker.exists())
        self.assertNotIn("passed", detail)
        self.assertNotIn("check_failed", detail)

    def _reviewed(self, packet: dict[str, Any]) -> str:
        return self.fleet.reviewed(
            self.plan, "--incident-id", str(packet["packet"]["incident_id"])
        )

    def _claims(self) -> str:
        return self.fleet.claims_file(
            self,
            self.fleet.allowing(self.fleet.transcript.statement_id(), "verify"),
        )
