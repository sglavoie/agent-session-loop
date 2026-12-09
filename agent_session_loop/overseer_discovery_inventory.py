"""Fleet inventory construction: read each run's two records and classify it.

Walks the state corpus and turns ``state.json`` and ``lock.json`` into the
:class:`~agent_session_loop.overseer_discovery.Candidate` values the models
module defines. Metadata-only and observational, as that module's docstring
describes: nothing here writes, reclaims or deletes a record.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import events, plans_files, state, state_plan_refs
from .overseer_discovery import (
    DISCOVERY_CONTRACT_VERSION,
    DISCOVERY_VERSION_KEY,
    PAUSED_AT_KEY,
    Candidate,
    Ineligibility,
    Inventory,
    Lifecycle,
    Ownership,
    RepositoryDeclaration,
)


def build_inventory(*, state_dir: str | Path | None = None) -> Inventory:
    """Walk the ASL state corpus and describe every run it holds.

    Unbounded by design. The bridge caps its projection at ``bridge_protocol.MAX_ROWS``
    because it serializes a frame for a queue view; an inventory that dropped
    runs past a display limit would silently narrow the fleet the overseer
    watches, and a run it never saw is indistinguishable from a run that does
    not exist.

    Ordering follows ``state.iter_plan_state_dirs``, which sorts the corpus by
    path, so two walks of an unchanged corpus agree.
    """
    root = state.state_root(state_dir)
    candidates: list[Candidate] = []
    warnings: list[str] = []
    complete = True

    try:
        state_dirs = list(state_plan_refs.iter_plan_state_dirs(root))
    except state.StateError as error:
        return Inventory(
            state_root=root,
            candidates=(),
            warnings=(f"state corpus is unreadable: {error}",),
            complete=False,
        )

    for plan_state_dir in state_dirs:
        candidate = _describe(plan_state_dir, warnings=warnings)
        if not candidate.record_observed:
            complete = False
        candidates.append(candidate)

    return Inventory(
        state_root=root,
        candidates=tuple(candidates),
        warnings=tuple(warnings),
        complete=complete,
    )


def _describe(plan_state_dir: Path, *, warnings: list[str]) -> Candidate:
    """Build one candidate from the two records a state directory publishes."""
    ownership = _read_ownership(plan_state_dir, warnings=warnings)
    record, problem = _read_json_object(plan_state_dir / events.STATE_FILE_NAME)
    if record is None:
        if problem is not None:
            warnings.append(f"{plan_state_dir.name}: {problem}")
        return _unobserved(plan_state_dir, ownership)

    plan_dir = _nonempty_str(record.get("plan_dir"))
    run_id = _nonempty_str(record.get("run_id"))
    workspace_root = _nonempty_str(record.get("workspace_root"))
    registry_digest = _nonempty_str(record.get("registry_digest"))
    contract_version = _coerce_version(record.get(DISCOVERY_VERSION_KEY))
    repositories, repositories_malformed = _read_repositories(
        record.get("repositories")
    )
    paused = bool(record.get("paused"))
    run_finished_at = _nonempty_str(record.get("run_finished_at"))

    reasons = _ineligibility(
        plan_state_dir=plan_state_dir,
        plan_dir=plan_dir,
        run_id=run_id,
        workspace_root=workspace_root,
        registry_digest=registry_digest,
        contract_version=contract_version,
        repositories=repositories,
        repositories_malformed=repositories_malformed,
        dry_run=bool(record.get("dry_run")),
    )

    return Candidate(
        state_dir=plan_state_dir,
        plan_dir=plan_dir,
        run_id=run_id,
        workspace_root=workspace_root,
        registry_digest=registry_digest,
        repositories=repositories,
        run_started_at=_nonempty_str(record.get("run_started_at")),
        run_finished_at=run_finished_at,
        paused=paused,
        pause_reason=_nonempty_str(record.get("pause_reason")),
        paused_at=_nonempty_str(record.get(PAUSED_AT_KEY)),
        contract_version=contract_version,
        ownership=ownership,
        lifecycle=_lifecycle(
            paused=paused,
            run_finished_at=run_finished_at,
            ownership=ownership,
        ),
        record_observed=True,
        ineligible_reasons=reasons,
        pause_recoverable=_persisted_policy_flag(record, "recoverable", paused),
        pause_user_action=_persisted_policy_action(record, paused),
    )


def _persisted_pause_policy(
    record: Mapping[str, Any], paused: bool
) -> Mapping[str, Any] | None:
    policy = record.get("pause_policy") if paused else None
    return policy if isinstance(policy, Mapping) else None


def _persisted_policy_flag(
    record: Mapping[str, Any], key: str, paused: bool
) -> bool | None:
    policy = _persisted_pause_policy(record, paused)
    value = policy.get(key) if policy is not None else None
    return value if isinstance(value, bool) else None


def _persisted_policy_action(record: Mapping[str, Any], paused: bool) -> str | None:
    policy = _persisted_pause_policy(record, paused)
    return _nonempty_str(policy.get("user_action")) if policy is not None else None


def _unobserved(plan_state_dir: Path, ownership: Ownership) -> Candidate:
    """The candidate an unreadable record produces.

    Every fact is absent and the lifecycle is ``unknown``, because a record this
    boundary could not read describes nothing -- least of all an ending.
    """
    return Candidate(
        state_dir=plan_state_dir,
        plan_dir=None,
        run_id=None,
        workspace_root=None,
        registry_digest=None,
        repositories=(),
        run_started_at=None,
        run_finished_at=None,
        paused=False,
        pause_reason=None,
        paused_at=None,
        contract_version=None,
        ownership=ownership,
        lifecycle="unknown",
        record_observed=False,
        ineligible_reasons=("record_unobserved",),
    )


def _lifecycle(
    *,
    paused: bool,
    run_finished_at: str | None,
    ownership: Ownership,
) -> Lifecycle:
    """Classify a run from its own record and its lock, in that order.

    A pause outranks a finish because a paused run *does* record a finish when
    its runner exits, and the pause is the fact the overseer's window is about.
    Only an explicit ``run_finished_at`` earns ``finished``; a run with neither
    a finish nor a demonstrably live owner is ``unknown``, which is the honest
    reading of a runner that was killed.
    """
    if paused:
        return "paused"
    if run_finished_at is not None:
        return "finished"
    if ownership.alive is True:
        return "running"
    return "unknown"


def _ineligibility(
    *,
    plan_state_dir: Path,
    plan_dir: str | None,
    run_id: str | None,
    workspace_root: str | None,
    registry_digest: str | None,
    contract_version: int | None,
    repositories: tuple[RepositoryDeclaration, ...],
    repositories_malformed: bool,
    dry_run: bool,
) -> tuple[Ineligibility, ...]:
    """Every reason this record cannot be taken to AgentMux, in a stable order."""
    reasons: list[Ineligibility] = []
    if contract_version is None:
        reasons.append("legacy_record")
    elif contract_version > DISCOVERY_CONTRACT_VERSION:
        reasons.append("unsupported_contract")
    if plan_dir is None:
        reasons.append("plan_identity_missing")
    elif not _identifies(plan_state_dir, plan_dir):
        reasons.append("plan_identity_mismatch")
    if run_id is None:
        reasons.append("run_identity_missing")
    if workspace_root is None or not repositories:
        reasons.append("repositories_undeclared")
    elif repositories_malformed:
        reasons.append("repository_declaration_malformed")
    if registry_digest is None:
        reasons.append("registry_digest_missing")
    if dry_run:
        reasons.append("dry_run")
    return tuple(reasons)


def _identifies(plan_state_dir: Path, plan_dir: str) -> bool:
    """Whether ``plan_dir`` is the plan this state directory was created for.

    The directory name *is* ``plans_files.path_sha256`` of the plan it belongs to, so
    recomputing it costs no read and turns a claimed identity into a checked
    one. A record whose ``plan_dir`` hashes elsewhere is ambiguous identity,
    which the shared requirements say must fail closed rather than pick a side.
    """
    try:
        return plans_files.path_sha256(plan_dir) == plan_state_dir.name
    except OSError, ValueError:
        return False


def _read_ownership(plan_state_dir: Path, *, warnings: list[str]) -> Ownership:
    """Read the lock as evidence about the owner, and change nothing.

    Deliberately not ``state.read_lock_info``: that reader reclaims a lock this
    host has proven dead, which is hygiene an inventory has no business
    performing. ``state.inspect_lock_info`` does not reclaim, but it addresses
    the lock by canonicalizing a plan directory this boundary has not validated
    yet -- so the file is read where it actually is, under the state directory
    already in hand.
    """
    record, problem = _read_json_object(plan_state_dir / state.LOCK_FILE_NAME)
    if record is None:
        if problem is not None:
            warnings.append(f"{plan_state_dir.name}: lock record {problem}")
        return Ownership.unowned()

    pid = _coerce_pid(record.get("pid"))
    hostname = _nonempty_str(record.get("hostname"))
    foreign_host = state.recorded_on_foreign_host(
        hostname, pid=pid, process_start=record.get("process_start")
    )
    alive: bool | None = None
    if pid is not None and not foreign_host:
        alive = state.is_pid_running(pid)
    return Ownership(
        lock_present=True,
        pid=pid,
        hostname=hostname,
        process_start=_nonempty_str(record.get("process_start")),
        foreign_host=foreign_host,
        alive=alive,
    )


def _read_json_object(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Return the JSON object at ``path``, or why it could not be observed.

    An absent file is not a problem worth warning about -- a plan that never
    locked has no lock, and a state directory can exist before its first
    ``state.json`` lands -- so it returns no message. Everything else does:
    unreadable and malformed are gaps in evidence a caller should be told about
    rather than gaps this boundary quietly fills in.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    except OSError as error:
        return None, f"is unreadable: {error}"
    except UnicodeDecodeError as error:
        return None, f"is malformed: {error}"
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as error:
        return None, f"is malformed: {error}"
    except RecursionError:
        # Not a ValueError: pathologically nested JSON raises it from the
        # decoder instead of a decode error.
        return None, "is malformed: nested too deeply to decode"
    if not isinstance(parsed, dict):
        return None, "is not a JSON object"
    return parsed, None


def _read_repositories(
    value: Any,
) -> tuple[tuple[RepositoryDeclaration, ...], bool]:
    """Parse the declared repository set, reporting whether any entry is unusable.

    A malformed entry does not silently shrink the set: the surviving entries
    are returned *and* the flag is raised, because a plan authorized on a subset
    of the repositories it actually touches is exactly the bypass the shared
    requirements forbid.
    """
    if not isinstance(value, list):
        return (), False
    declarations: list[RepositoryDeclaration] = []
    malformed = False
    for entry in value:
        if not isinstance(entry, dict):
            malformed = True
            continue
        alias = _nonempty_str(entry.get("alias"))
        resolved_root = _nonempty_str(entry.get("resolved_root"))
        if alias is None or resolved_root is None:
            malformed = True
            continue
        declarations.append(
            RepositoryDeclaration(
                alias=alias,
                path=_nonempty_str(entry.get("path")) or "",
                origin=_nonempty_str(entry.get("origin")) or "",
                resolved_root=resolved_root,
            )
        )
    return tuple(declarations), malformed


def _coerce_version(value: Any) -> int | None:
    """Read the published contract version, refusing anything that is not one.

    ``bool`` is rejected explicitly because it is an ``int`` in Python, and a
    record carrying ``true`` says nothing about which vocabulary it speaks.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _coerce_pid(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _nonempty_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None
