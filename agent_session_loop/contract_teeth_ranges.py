"""Resolve the revision ranges ``asl contract-teeth`` runs a recipe across."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import events as events_module
from . import state
from .contract_teeth_models import RangeSource, RepositoryRange, TeethError
from .git_subprocess import run_git
from .plans_files import canonicalize_path
from .repository_evidence_worktrees import split_linked_worktree_key
from .verification_models import (
    VerificationContext,
)

_COMMIT_FINISHED = "commit_finished"
_TURN_FINISHED = "turn_finished"


# --------------------------------------------------------------------------
# Revision ranges
# --------------------------------------------------------------------------


def _git_line(cwd: Path, *args: str) -> str | None:
    try:
        completed = run_git(cwd, args)
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    output = completed.stdout.strip()
    return output or None


def _resolve_commit(source_root: Path, revision: str, *, label: str) -> str:
    """Return the full commit id ``revision`` names in ``source_root``."""
    if not revision or revision.startswith("-"):
        raise TeethError("invalid-revision", f"{label}: invalid revision {revision!r}")
    resolved = _git_line(
        source_root, "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"
    )
    if resolved is None:
        raise TeethError(
            "invalid-revision",
            f"{label}: {revision!r} is not a commit in {source_root}",
        )
    return resolved


def _session_of(payload: Mapping[str, Any]) -> str:
    return str(payload.get("session_id", payload.get("session")))


def _alias_for_key(key: str) -> str | None:
    """``"."`` is the legacy repository; any other key is a registered alias."""
    return None if key in ("", ".") else key


def _head_transitions(
    record: Mapping[str, Any],
) -> Iterator[tuple[str | None, str, str]]:
    """Yield ``(alias, before, after)`` for every HEAD move ``record`` journals.

    A ``turn_finished`` event's write guard compares each registered checkout
    before and after the turn, so it sees commits the worker made itself; a
    ``commit_finished`` event is a commit the runner made for the session after
    its turn. Linked-worktree keys are skipped: their HEAD is not the
    registered checkout's.
    """
    payload = record.get("payload")
    if not isinstance(payload, Mapping):
        return
    name = record.get("name")
    if name == _COMMIT_FINISHED:
        if payload.get("success") is not True:
            return
        before = payload.get("head_before")
        after = payload.get("head_after")
        alias_value = payload.get("repository_alias", payload.get("repo"))
        alias = alias_value if isinstance(alias_value, str) and alias_value else None
        if isinstance(before, str) and isinstance(after, str) and before != after:
            yield alias, before, after
        return
    if name != _TURN_FINISHED:
        return
    guard = payload.get("workspace_write_guard")
    changed = guard.get("changed") if isinstance(guard, Mapping) else None
    if not isinstance(changed, Mapping):
        return
    for key, entry in changed.items():
        if not isinstance(key, str) or not isinstance(entry, Mapping):
            continue
        if split_linked_worktree_key(key) is not None:
            continue
        before = entry.get("head_before")
        after = entry.get("head_after")
        if isinstance(before, str) and isinstance(after, str) and before != after:
            yield _alias_for_key(key), before, after


def recorded_session_ranges(
    event_records: Sequence[Mapping[str, Any]], session_id: str
) -> tuple[str | None, dict[str | None, tuple[str, str]]]:
    """Return ``(run_id, {alias: (before, after)})`` from the run journal.

    HEAD moves come from the session's ``turn_finished`` write-guard evidence
    (commits the worker made) and its successful ``commit_finished`` events
    (commits the runner made), for exactly ``session_id``. Only the most
    recent run that moved a HEAD for the session counts, so a session reopened
    and run again is judged by its latest attempt. Within that run, each
    repository's range starts at its first move's ``head_before`` and ends at
    its last move's ``head_after``, in journal order.
    """
    by_run: dict[str, list[tuple[str | None, str, str]]] = {}
    latest: str | None = None
    for record in event_records:
        payload = record.get("payload")
        if not isinstance(payload, Mapping) or _session_of(payload) != session_id:
            continue
        transitions = list(_head_transitions(record))
        if not transitions:
            continue
        run_id = str(payload.get("run_id") or "")
        by_run.setdefault(run_id, []).extend(transitions)
        # The run that moved a HEAD last is the session's latest attempt.
        latest = run_id
    if latest is None:
        return None, {}
    ranges: dict[str | None, tuple[str, str]] = {}
    for alias, head_before, head_after in by_run[latest]:
        if alias in ranges:
            ranges[alias] = (ranges[alias][0], head_after)
        else:
            ranges[alias] = (head_before, head_after)
    return latest or None, ranges


def parse_revision_overrides(
    values: Sequence[str] | None, *, option: str, registered: bool
) -> dict[str | None, str]:
    """Parse repeated ``--base``/``--after`` values into ``{alias: revision}``.

    A legacy plan takes one bare ``REV``; a registered plan takes
    ``ALIAS=REV`` per repository.
    """
    overrides: dict[str | None, str] = {}
    for value in values or ():
        if registered:
            alias, separator, revision = value.partition("=")
            if not separator or not alias or not revision:
                raise TeethError(
                    "input-error",
                    f"{option} {value!r}: a registered plan needs ALIAS=REV",
                )
            key: str | None = alias
        else:
            if "=" in value and not value.startswith("="):
                alias, _separator, revision = value.partition("=")
                raise TeethError(
                    "input-error",
                    f"{option} {value!r}: a single-repository plan takes a bare "
                    f"revision, not {alias}=...",
                )
            key, revision = None, value
        if key in overrides:
            raise TeethError(
                "input-error",
                f"{option} names {'the repository' if key is None else key} twice",
            )
        overrides[key] = revision
    return overrides


@dataclass(frozen=True)
class _Checkout:
    alias: str | None
    source_root: Path
    relative: str


def _legacy_checkout(cwd: Path) -> tuple[_Checkout, Path]:
    """Return the legacy checkout and ``cwd``'s offset inside its top level."""
    top_level = _git_line(cwd, "rev-parse", "--show-toplevel")
    if top_level is None:
        raise TeethError(
            "cwd-error", f"contract-teeth needs a Git checkout; {cwd} is not one"
        )
    source_root = canonicalize_path(top_level)
    offset = canonicalize_path(cwd).relative_to(source_root)
    return _Checkout(alias=None, source_root=source_root, relative="."), offset


def resolve_ranges(
    *,
    session_id: str,
    context: VerificationContext,
    event_records: Sequence[Mapping[str, Any]],
    base_overrides: Mapping[str | None, str],
    after_overrides: Mapping[str | None, str],
) -> tuple[tuple[RepositoryRange, ...], Path]:
    """Build every repository's range; return it with the legacy cwd offset."""
    offset = Path(".")
    checkouts: list[_Checkout] = []
    if context.workspace is None:
        checkout, offset = _legacy_checkout(context.root)
        checkouts.append(checkout)
    else:
        for repository in context.workspace.repositories:
            checkouts.append(
                _Checkout(
                    alias=repository.repository.alias,
                    source_root=repository.root,
                    relative=repository.repository.path,
                )
            )
    known = {checkout.alias for checkout in checkouts}
    for overrides, option in ((base_overrides, "--base"), (after_overrides, "--after")):
        unknown = sorted(str(key) for key in overrides if key not in known)
        if unknown:
            raise TeethError(
                "input-error",
                f"{option} names repositories the plan does not register: "
                + ", ".join(unknown),
            )

    run_id, recorded = recorded_session_ranges(event_records, session_id)
    if context.workspace is None and None not in recorded and len(recorded) == 1:
        # A legacy plan's commits carry no alias; tolerate one that does.
        recorded = {None: next(iter(recorded.values()))}

    if not recorded and not base_overrides:
        raise TeethError(
            "no-recorded-range",
            f"no recorded commit for session {session_id}, so its starting "
            "revision is unknown; pass --base",
        )

    ranges: list[RepositoryRange] = []
    for checkout in checkouts:
        label = checkout.alias or "repository"
        record = recorded.get(checkout.alias)
        head = _git_line(checkout.source_root, "rev-parse", "HEAD")
        if head is None:
            raise TeethError(
                "cwd-error", f"{label}: could not read HEAD in {checkout.source_root}"
            )
        after_source: RangeSource
        before_source: RangeSource
        if checkout.alias in after_overrides:
            after = after_overrides[checkout.alias]
            after_source = "explicit"
        elif record is not None:
            after = record[1]
            after_source = "recorded"
        else:
            after = head
            after_source = "unchanged"
        if checkout.alias in base_overrides:
            before = base_overrides[checkout.alias]
            before_source = "explicit"
        elif record is not None:
            before = record[0]
            before_source = "recorded"
        else:
            before = after
            before_source = "unchanged"
        ranges.append(
            RepositoryRange(
                alias=checkout.alias,
                source_root=checkout.source_root,
                relative=checkout.relative,
                before=_resolve_commit(
                    checkout.source_root, before, label=f"{label} before"
                ),
                after=_resolve_commit(
                    checkout.source_root, after, label=f"{label} after"
                ),
                before_source=before_source,
                after_source=after_source,
                run_id=run_id if record is not None else None,
            )
        )
    if not any(entry.changed for entry in ranges):
        raise TeethError(
            "empty-range",
            f"session {session_id}'s before and after revisions are identical, "
            "so there is no work to take away",
        )
    return tuple(ranges), offset


def plan_event_records(
    plan_dir: str | Path, state_dir: str | Path | None
) -> list[dict[str, Any]]:
    event_path = state.plan_state_dir(plan_dir, state_dir) / "events.jsonl"
    return events_module.read_event_records(event_path)
