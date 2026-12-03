"""Prove a session's Verify recipe can fail: ``asl contract-teeth``.

A completion contract only means something if its gates would catch the work
being absent. This module checks that by running a session's ``Verify`` recipe
twice, each time in fresh scratch worktrees rather than the operator's
checkout: once at the revision the session finished on (the *after* side) and
once at the revision it started from (the *before* side). A recipe that passes
after and fails before *bites*; one that passes on both sides is *toothless*,
because it would have passed had the session done nothing.

The revision range comes from the plan's own run history when it can. A
``turn_finished`` event's write-guard evidence records each registered
checkout's HEAD before and after the turn (commits the worker made), and a
``commit_finished`` event records a commit the runner made for the session.
For a session, the most recent run that moved a HEAD for it supplies the
range: the first move's ``head_before`` and the last move's ``head_after``,
per repository. An explicit ``--base``/``--after`` overrides either side.

Both sides run in clean checkouts, so a recipe that needs untracked setup (an
installed virtualenv, ``node_modules``) fails on the after side too. That is
reported as *inconclusive* rather than as teeth: a gate that cannot pass on a
clean checkout of the session's own result proves nothing by failing before it.

Nothing here writes outside the scratch directory except ``git worktree``
bookkeeping in each source repository, which :func:`_scratch_worktrees`
removes again (``git worktree remove`` then ``git worktree prune``) on every
exit path unless the caller asks to keep the worktrees.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import events as events_module
from . import plans_errors, plans_registry, state, workspaces
from .contracts import CompletionContract
from .git_subprocess import run_git
from .plans_files import canonicalize_path
from .repository_evidence_worktrees import split_linked_worktree_key
from .verification_models import (
    CheckResult,
    VerificationContext,
    VerificationResult,
)
from .verification_run import run_verification

Verdict = Literal["bites", "toothless", "inconclusive"]
Side = Literal["after", "before"]
RangeSource = Literal["recorded", "explicit", "unchanged"]

VERDICT_BITES: Verdict = "bites"
VERDICT_TOOTHLESS: Verdict = "toothless"
VERDICT_INCONCLUSIVE: Verdict = "inconclusive"

#: Per-gate outcomes across the two sides. ``bites``: passes after, fails
#: before. ``blunt``: passes on both sides (normal for lint-style gates, which
#: is why only the recipe as a whole is judged). ``unproven``: fails after, so
#: its before result says nothing.
GateTeeth = Literal["bites", "blunt", "unproven"]

_COMMIT_FINISHED = "commit_finished"
_TURN_FINISHED = "turn_finished"


class TeethError(plans_errors.PlanError):
    """A teeth check that could not be set up; ``reason`` is the JSON reason."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class RepositoryRange:
    """The before and after revisions of one repository for one session.

    ``alias`` is ``None`` for a legacy single-repository plan. ``source_root``
    is the Git top-level the worktrees are created from, and ``relative`` is
    where that checkout sits inside a side's scratch root: the registry path
    for a registered plan, ``"."`` for a legacy one.
    """

    alias: str | None
    source_root: Path
    relative: str
    before: str
    after: str
    before_source: RangeSource
    after_source: RangeSource
    run_id: str | None = None

    @property
    def changed(self) -> bool:
        return self.before != self.after

    def payload(self) -> dict[str, Any]:
        return {
            "repo": self.alias,
            "source_root": str(self.source_root),
            "before": self.before,
            "after": self.after,
            "before_source": self.before_source,
            "after_source": self.after_source,
            "run_id": self.run_id,
            "changed": self.changed,
        }


@dataclass(frozen=True)
class GateComparison:
    name: str
    kind: str
    repo: str | None
    after: str
    before: str | None
    teeth: GateTeeth
    before_failure_reason: str | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.kind,
            "repo": self.repo,
            "after": self.after,
            "before": self.before,
            "teeth": self.teeth,
            "before_failure_reason": self.before_failure_reason,
        }


@dataclass(frozen=True)
class TeethResult:
    session_id: str
    verdict: Verdict
    ranges: tuple[RepositoryRange, ...]
    after: VerificationResult
    before: VerificationResult | None
    gates: tuple[GateComparison, ...]
    scratch_dir: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def biting_gates(self) -> tuple[str, ...]:
        return tuple(gate.name for gate in self.gates if gate.teeth == "bites")

    def payload(self) -> dict[str, Any]:
        return {
            "session": self.session_id,
            "verdict": self.verdict,
            "ranges": [entry.payload() for entry in self.ranges],
            "after_passed": self.after.passed,
            "before_passed": None if self.before is None else self.before.passed,
            "gates": [gate.payload() for gate in self.gates],
            "biting_gates": list(self.biting_gates),
            "scratch_dir": self.scratch_dir,
            "notes": list(self.notes),
        }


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


# --------------------------------------------------------------------------
# Scratch worktrees
# --------------------------------------------------------------------------


@contextmanager
def _scratch_worktrees(
    ranges: Sequence[RepositoryRange], *, keep: bool
) -> Iterator[dict[Side, Path]]:
    """Check each side's revisions out under one scratch directory.

    Yields ``{"after": root, "before": root}``. Every worktree is detached, so
    no branch is created, and each is removed from its source repository's
    worktree list again on exit unless ``keep`` is set.
    """
    scratch = canonicalize_path(tempfile.mkdtemp(prefix="asl-contract-teeth-"))
    created: list[tuple[Path, Path]] = []
    try:
        roots: dict[Side, Path] = {}
        side: Side
        for side in ("after", "before"):
            side_root = scratch / side
            side_root.mkdir()
            roots[side] = side_root
            for entry in ranges:
                target = side_root / entry.relative
                target.parent.mkdir(parents=True, exist_ok=True)
                revision = entry.after if side == "after" else entry.before
                try:
                    completed = run_git(
                        entry.source_root,
                        [
                            "worktree",
                            "add",
                            "--detach",
                            "--quiet",
                            str(target),
                            revision,
                        ],
                    )
                except OSError as error:
                    raise TeethError(
                        "worktree-error", f"could not run git worktree add: {error}"
                    ) from error
                if completed.returncode != 0:
                    raise TeethError(
                        "worktree-error",
                        f"git worktree add {revision[:12]} failed in "
                        f"{entry.source_root}: {completed.stderr.strip()}",
                    )
                created.append((entry.source_root, target))
        yield roots
    finally:
        if not keep:
            for source_root, target in reversed(created):
                with suppress(OSError):
                    run_git(source_root, ["worktree", "remove", "--force", str(target)])
            shutil.rmtree(scratch, ignore_errors=True)
            for source_root in {source for source, _target in created}:
                with suppress(OSError):
                    run_git(source_root, ["worktree", "prune"])


def _side_context(
    context: VerificationContext,
    side_root: Path,
    *,
    offset: Path,
    plan_dir: str | Path,
) -> VerificationContext:
    if context.workspace is None:
        return VerificationContext.legacy(side_root / offset, plan_dir=plan_dir)
    registry = plans_registry.read_repository_registry(plan_dir)
    if registry is None:  # pragma: no cover - the caller resolved a workspace
        raise TeethError("malformed-plan", "the plan's repository registry vanished")
    try:
        workspace = workspaces.resolve_workspace(side_root, registry)
    except workspaces.WorkspaceError as error:
        raise TeethError(
            "worktree-error", f"scratch workspace did not resolve: {error}"
        ) from error
    return VerificationContext.resolved_workspace(workspace)


# --------------------------------------------------------------------------
# Judging
# --------------------------------------------------------------------------


def _gate_results(result: VerificationResult) -> dict[str, CheckResult]:
    diagnostics = set(result.diagnostic_names)
    return {
        check.name: check for check in result.checks if check.name not in diagnostics
    }


def compare_gates(
    after: VerificationResult, before: VerificationResult | None
) -> tuple[GateComparison, ...]:
    before_gates = {} if before is None else _gate_results(before)
    comparisons: list[GateComparison] = []
    for name, after_check in _gate_results(after).items():
        before_check = before_gates.get(name)
        teeth: GateTeeth
        if after_check.status != "pass":
            teeth = "unproven"
        elif before_check is not None and before_check.status != "pass":
            teeth = "bites"
        else:
            teeth = "blunt"
        comparisons.append(
            GateComparison(
                name=name,
                kind=after_check.kind,
                repo=after_check.repo,
                after=after_check.status,
                before=None if before_check is None else before_check.status,
                teeth=teeth,
                before_failure_reason=(
                    None if before_check is None else before_check.failure_reason
                ),
            )
        )
    return tuple(comparisons)


def judge(after: VerificationResult, before: VerificationResult | None) -> Verdict:
    if not after.passed or before is None:
        return VERDICT_INCONCLUSIVE
    return VERDICT_TOOTHLESS if before.passed else VERDICT_BITES


def check_teeth(
    contract: CompletionContract,
    *,
    plan_dir: str | Path,
    context: VerificationContext,
    ranges: Sequence[RepositoryRange],
    offset: Path,
    keep_worktrees: bool = False,
) -> TeethResult:
    """Run the recipe after then before; skip the before side if after fails."""
    notes: list[str] = []
    with _scratch_worktrees(ranges, keep=keep_worktrees) as roots:
        after_context = _side_context(
            context, roots["after"], offset=offset, plan_dir=plan_dir
        )
        after_result = run_verification(contract, context=after_context)
        before_result: VerificationResult | None = None
        if after_result.passed:
            before_context = _side_context(
                context, roots["before"], offset=offset, plan_dir=plan_dir
            )
            before_result = run_verification(contract, context=before_context)
        else:
            notes.append(
                "the recipe fails on a clean checkout of the session's result, so "
                "the before side was not run; a gate that needs untracked setup "
                "(a virtualenv, installed packages, build output) fails here"
            )
        scratch_dir = str(roots["after"].parent) if keep_worktrees else None
    verdict = judge(after_result, before_result)
    if verdict == VERDICT_TOOTHLESS:
        notes.append(
            "every gate passes without the session's changes: add a check that "
            "only the finished work satisfies"
        )
    return TeethResult(
        session_id=contract.session_id.value,
        verdict=verdict,
        ranges=tuple(ranges),
        after=after_result,
        before=before_result,
        gates=compare_gates(after_result, before_result),
        scratch_dir=scratch_dir,
        notes=tuple(notes),
    )
