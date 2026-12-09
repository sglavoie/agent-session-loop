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
bookkeeping for the scratch worktrees, which :func:`_scratch_worktrees`
removes by path on exit unless the caller asks to keep them.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path

from . import plans_registry, workspaces
from .contract_teeth_models import (
    VERDICT_BITES,
    VERDICT_INCONCLUSIVE,
    VERDICT_TOOTHLESS,
    GateComparison,
    GateTeeth,
    Side,
    TeethError,
    TeethResult,
    Verdict,
)
from .contract_teeth_ranges import RepositoryRange
from .contracts import CompletionContract
from .git_subprocess import run_git
from .plans_files import canonicalize_path
from .verification_models import (
    CheckResult,
    VerificationContext,
    VerificationResult,
)
from .verification_run import run_verification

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
