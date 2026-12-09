# mypy: ignore-errors
# ruff: noqa
# ruff: noqa: F821
"""Settlement for retained work when a turn pauses recoverably."""

from . import commit_settlement_groups as _groups
from . import commit_settlement_ledger as _ledger
from . import commit_settlement_paused_messages as _messages
from . import commit_settlement_targets as _targets
from . import commit_settlement_types as _types

for _module in (_types, _ledger, _targets, _groups, _messages):
    globals().update(
        {
            name: value
            for name, value in vars(_module).items()
            if not name.startswith("__")
        }
    )


def _paused_work_commit_targets(
    verification_context: verification_models.VerificationContext,
    *,
    guard: Mapping[str, Any],
    whole_workspace: bool,
) -> list[dict[str, Any]]:
    """Which repositories a recoverable pause owes a retained-work commit in.

    No staging is invented here. The retained work is settled with exactly the
    selection the accepted path would have used for the same boundary, because
    a pause that stages *more* than the accepted commit would have would sweep
    up whatever else is in the tree under a message that claims to describe one
    turn.

    Under ``--commit-at-end`` (``whole_workspace``) that selection is the
    end-of-run sweep, which already falls back to the single dirty target when
    there is no workspace, so the legacy case needs no branch of its own.
    Otherwise it is the session selection: the write guard's evidence in a
    registered workspace, and the one dirty repository in a legacy one.

    ``guard`` is the paused turn's ``workspace_write_guard`` evidence. It is
    read only on the registered session branch, and it is validated rather than
    trusted there: a guard that did not pass raises before any group exists,
    which is what keeps a pause from committing changes no guard ever cleared.
    """
    if whole_workspace:
        return _registered_end_commit_targets(verification_context)
    if verification_context.workspace is None:
        return _dirty_commit_targets(verification_context)
    return _registered_session_commit_targets(verification_context, guard)


def _commit_target_residue(target: Mapping[str, Any]) -> dict[str, Any] | None:
    """Name what is still dirty in ``target`` after a commit ran against it.

    ``None`` for a target this probe found clean, and a row for every other
    answer. The staging a session commit uses is derived from the write guard's
    evidence, and a linked worktree alias falls back to a repository-wide stage
    instead, so neither shape is guaranteed to have taken everything in the
    tree with it — and a commit that refused took nothing at all. The
    relaunch's startup gate reads the whole tree, so anything left behind is
    what will still block it; naming it in the record is what keeps the
    settlement from reporting an outcome the next process disagrees with.

    Three row shapes, because the probe has three answers rather than two.
    Clean is ``None`` and is reported by omission. Dirty carries ``clean:
    False`` and the repository-qualified ``dirty_paths``. And git failing to
    answer carries ``clean: None`` with the failure in ``error``: the probe
    runs after a commit that may itself have failed *because* the repository
    is unreadable, and the settlement is on its way to a pause it must not
    replace with a crash, so an unanswerable target is recorded as
    undetermined rather than raised or silently read as clean. ``error`` is
    ``None`` on the other rows so a reader never has to ask whether the key
    exists.

    ``_commit_target_is_clean`` is the cleanliness verdict rather than the
    NUL-framed listing below it, because it is the same measurement the target
    resolvers and the group's own skip-clean check make; the second call is
    what names the paths the first only counted.
    """
    alias = target.get("alias")
    try:
        if _commit_target_is_clean(target):
            return None
        status = review_guard_git._run_git(
            Path(str(target["root"])),
            ["status", "--porcelain", "-z", "--untracked-files=all"],
        )
        if status.returncode != 0:
            detail = status.stderr.strip() or status.stdout.strip()
            raise RunError(
                f"could not inspect git status: {detail}"
                if detail
                else "could not inspect git status"
            )
    except RunError as failure:
        return {
            "alias": alias,
            "clean": None,
            "dirty_paths": [],
            "error": str(failure),
        }
    paths = review_guard._porcelain_dirty_paths(status.stdout)
    return {
        "alias": alias,
        "clean": False,
        "dirty_paths": [
            f"{alias}:{path}" if alias is not None else path for path in paths
        ],
        "error": None,
    }


def _repair_number(value: Any) -> int | None:
    """Read one repair counter out of the pause details, never recomputing it."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _repair_flag(value: Any) -> bool | None:
    """Read the repair-exhausted verdict out of the pause details."""
    return value if isinstance(value, bool) else None


def _paused_work_commit_is_owed(
    retained: RetainedWorkContext,
    *,
    pause_reason: str,
    commit_mode: str | None,
    pause_details: Mapping[str, Any] | None = None,
    pause_verdict: Mapping[str, Any] | None = None,
) -> bool:
    """Whether this pause owes the work its turn retained a commit.

    Three refusals, each of them the same rule the accepted path already
    applies. A review session is never auto-committed. A pause a machine cannot
    recover from is one a human is about to inspect, and the retention of its
    dirt is the whole point of the gate that caused it. And a run with no
    commit mode owes no commit at all — unless it is a repair child, which owns
    its own commit precisely because its parent's mode did not reach it.
    """
    if retained.is_review_session:
        return False
    verdict = pause_policy.classify_pause(pause_reason, pause_details)
    if not verdict["recoverable"] or verdict["requires_user"]:
        return False
    if pause_verdict and (
        pause_verdict.get("recoverable") is False
        or pause_verdict.get("requires_user") is True
    ):
        return False
    return commit_mode is not None or retained.is_repair_session


def _settle_paused_retained_work(
    *,
    event_path: Path,
    payload: dict[str, Any],
    progress: run_reporting._ProgressReporter,
    verification_context: verification_models.VerificationContext,
    run_dir: Path,
    run_id: str,
    retained: RetainedWorkContext,
    pause_reason: str,
    pause_details: Mapping[str, Any],
    commit_mode: str | None,
    generation: run_commit._CommitGeneration,
    soft_fail: CommitSoftFail,
    persistence: run_persistence._RunPersistence | None = None,
) -> dict[str, Any] | None:
    """Commit the work a recoverable pause retained, and record what happened.

    ``None`` means this pause owed nothing (see
    :func:`_paused_work_commit_is_owed`); every other outcome — including
    finding nothing to commit — returns the record it wrote.

    The repair attempt numbers are *read* from ``pause_details`` rather than
    recomputed. ``session_verification`` has already adjudicated them against
    the session's failure history and merged them into the pause details, so a
    second count here would be a second opinion about a budget that has one
    owner. A value the details do not carry, or carry in the wrong type, reads
    as ``None`` rather than as a number this module invented.

    Nothing raises out of here. A resolution that refuses, a group that fails
    and a commit that comes back unsuccessful all land in the same record with
    ``result: "failed"`` and are handed to ``soft_fail``, which re-arms the
    group for a retry when there is a durable group to retry. When there is
    not — a guard that did not pass raises before any group is created — the
    failure is recorded with no group at all, and the retained work stays in
    the tree for the human that pause is already waiting on.

    A failure still names its residue, because ``result: "failed"`` says the
    group did not finish rather than that nothing moved. Every resolved target
    is re-probed on every outcome: a commit that refused outright left all of
    its target's dirt behind, a commit whose head advanced onto a still-dirty
    tree left part of it, and a partial multi-repository failure left one
    target dirty beside targets it had already committed clean. The group's
    verdict stays the group's; which paths the next process's startup gate
    will refuse over is knowable here, and only here.

    The sentence handed to ``soft_fail`` is rendered from those same facts —
    the group, the failing commit and the residue — by
    :func:`_paused_work_failure_message` rather than being one fixed string,
    because a failed settlement may still have written to the history: a commit
    whose head advanced onto a dirty tree committed the turn's intended path,
    and a group that stopped on its second repository committed its first. A
    message that told the operator otherwise would be the only part of the
    record that disagreed with the history.
    """
    if not _paused_work_commit_is_owed(
        retained,
        pause_reason=pause_reason,
        commit_mode=commit_mode,
        pause_details=pause_details,
        pause_verdict=payload.get("pause_policy"),
    ):
        return None
    persistence = run_persistence._run_persistence(persistence)
    repair_attempt = _repair_number(pause_details.get("verification_repair_attempt"))
    repair_max_attempts = _repair_number(
        pause_details.get("verification_repair_max_attempts")
    )
    repair_exhausted = _repair_flag(pause_details.get("verification_repair_exhausted"))

    targets: list[dict[str, Any]] = []
    group: dict[str, Any] | None = None
    failed_commit: dict[str, Any] | None = None
    error: str | None = None
    try:
        targets = _paused_work_commit_targets(
            verification_context,
            guard=retained.turn_payload.get("workspace_write_guard") or {},
            whole_workspace=commit_mode == run_selection.COMMIT_MODE_END,
        )
        if targets:
            message = run_commit_paused._paused_work_commit_message(
                session_label=retained.session_label,
                pause_reason=pause_reason,
                commit_mode=commit_mode,
                repair_attempt=repair_attempt,
                repair_max_attempts=repair_max_attempts,
                run_id=run_id,
                repair_exhausted=repair_exhausted,
            )
            message_file = run_commit_paused._write_paused_work_message(
                retained.artifact_dir, message
            )
            group, failed_commit = _run_commit_group(
                event_path=event_path,
                payload=payload,
                progress=progress,
                verification_context=verification_context,
                run_dir=run_dir,
                run_id=run_id,
                session_id=retained.session_id,
                targets=targets,
                generation=dataclasses.replace(generation, message_file=message_file),
                scope=commit_groups.GROUP_SCOPE_SESSION_PAUSED,
                verbatim_message=message,
                persistence=persistence,
            )
    except (RunError, commit_groups.CommitGroupError) as failure:
        error = str(failure)

    failed = error is not None or failed_commit is not None
    residue = [
        row
        for row in (_commit_target_residue(target) for target in targets)
        if row is not None
    ]
    if failed:
        result = "failed"
    elif not targets:
        result = "no-changes"
    elif residue:
        result = "committed-with-residue"
    else:
        result = "committed"

    record: dict[str, Any] = {
        "guard": PAUSED_WORK_COMMIT_GUARD,
        "pause_reason": pause_reason,
        "commit_mode": commit_mode,
        "result": result,
        "verification_repair_attempt": repair_attempt,
        "verification_repair_max_attempts": repair_max_attempts,
        "verification_repair_exhausted": repair_exhausted,
        "commit_group": group,
        "commit": failed_commit,
        "error": error,
        "residue": {"repositories": residue},
    }
    with persistence.lock:
        retained.turn_payload[PAUSED_WORK_COMMIT_KEY] = record
        persistence.append_event(
            event_path,
            events.PAUSED_WORK_COMMITTED_EVENT,
            {"run_id": run_id, "session_id": retained.session_id, **record},
        )
        persistence.write_state(payload)
    if failed:
        soft_fail(
            scope=commit_groups.GROUP_SCOPE_SESSION_PAUSED,
            session_id=retained.session_id,
            group=group,
            commit=failed_commit,
            error=error,
            message=_paused_work_failure_message(
                pause_reason=pause_reason,
                session_label=retained.session_label,
                group=group,
                commit=failed_commit,
                residue=residue,
            ),
        )
    return record
