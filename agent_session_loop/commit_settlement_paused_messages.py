# mypy: ignore-errors
# ruff: noqa
# ruff: noqa: F821
"""Operator-facing failure sentences for a paused turn's retained-work commit."""

from . import commit_settlement_types as _types

globals().update(
    {name: value for name, value in vars(_types).items() if not name.startswith("__")}
)


#: The ``status_result`` values that mean the commit itself landed even though
#: the commit boundary still called the attempt unsuccessful.
#: ``run_commit._commit_status_result`` reaches either of them only after a zero
#: exit that moved ``HEAD``: ``dirty-after-commit`` is a moved head over a tree
#: that still holds something, and ``status-unavailable`` is a moved head whose
#: tree could not be re-read. Every other unsuccessful classification —
#: ``nonzero-exit``, ``missing-head``, ``unchanged-head`` — means nothing
#: reached the history. The classification is read rather than re-derived from
#: ``head_before`` and ``head_after`` so the settlement and the commit boundary
#: never disagree about what landed; a new value there belongs in this set or
#: deliberately outside it.
LANDED_COMMIT_STATUS_RESULTS: frozenset[str] = frozenset(
    {"dirty-after-commit", "status-unavailable"}
)

#: How many residue paths one soft-failure message names before it stops
#: listing and points at the record instead. That message is durable — it is
#: what ``commit_failures`` carries and what the supervisor audit bundle
#: shows — so it names enough paths to act on and leaves the rest to
#: ``paused_work_commit.residue``, which is complete by construction.
MAX_NAMED_RESIDUE_PATHS = 5

#: How many repositories the same message names before it points at
#: ``commit_group.successful_repositories`` instead. A workspace may declare
#: many repositories and a partial failure may have committed most of them; the
#: sentence exists to correct the claim that *none* of the work landed, which
#: the first few names already do.
MAX_NAMED_COMMITTED_REPOSITORIES = 3


def _paused_work_residue_paths(residue: Sequence[Mapping[str, Any]]) -> list[str]:
    """Every repository-qualified path the residue probe named, in probe order."""
    return [str(path) for row in residue for path in row.get("dirty_paths") or ()]


def _repository_label(row: Mapping[str, Any]) -> str | None:
    """The name an operator knows one commit-group repository row by.

    The alias when the workspace registered one, and the row's key otherwise —
    which is :data:`commit_groups.LEGACY_REPOSITORY_KEY` for the single
    unregistered repository, the only case where the two differ.
    """
    alias = row.get("alias")
    if isinstance(alias, str) and alias:
        return alias
    key = row.get("key")
    return key if isinstance(key, str) and key else None


def _committed_repository_labels(group: Mapping[str, Any] | None) -> list[str]:
    """The repositories a group already committed, in the order it committed them.

    Read from the group's own ``successful_repositories`` rather than
    re-derived, so the sentence and the structured record cannot disagree about
    which repositories moved. A settlement that failed before any group existed
    has no rows to read and answers with none, which is exactly what it knows.
    """
    rows = (group or {}).get("successful_repositories")
    if not isinstance(rows, list):
        return []
    return [
        label
        for row in rows
        if isinstance(row, Mapping) and (label := _repository_label(row)) is not None
    ]


def _failed_repository_label(group: Mapping[str, Any] | None) -> str | None:
    """The repository a group stopped on, named as the operator knows it.

    ``failed_alias`` is a repository *key*, so it is resolved through the
    group's own repository rows rather than printed raw.
    """
    failed_alias = (group or {}).get("failed_alias")
    if not isinstance(failed_alias, str) or not failed_alias:
        return None
    rows = (group or {}).get("repositories")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, Mapping) and row.get("key") == failed_alias:
                return _repository_label(row) or failed_alias
    return failed_alias


def _named_with_overflow(values: Sequence[str], *, limit: int, record: str) -> str:
    """List at most ``limit`` names and point at ``record`` for the rest."""
    named = ", ".join(values[:limit])
    remaining = len(values) - limit
    if remaining > 0:
        named = f"{named} and {remaining} more in {record}"
    return named


def _residue_clause(residue: Sequence[Mapping[str, Any]]) -> str | None:
    """What the worktree still holds, or ``None`` when the probe named nothing."""
    paths = _paused_work_residue_paths(residue)
    if not paths:
        return None
    named = _named_with_overflow(
        paths,
        limit=MAX_NAMED_RESIDUE_PATHS,
        record="paused_work_commit.residue",
    )
    return f"the worktree still holds {named}"


def _paused_work_failure_message(
    *,
    pause_reason: str,
    session_label: str,
    group: Mapping[str, Any] | None,
    commit: Mapping[str, Any] | None,
    residue: Sequence[Mapping[str, Any]],
) -> str:
    """Say what a failed settlement actually did to the repository.

    ``result: "failed"`` is one word about the group, and the sentence beside
    it is what an operator acts on: it is the ``message`` on the durable
    ``commit_failures`` entry, the text the progress line prints, and the text
    the supervisor audit bundle carries. Three different failures produce that
    one word and they ask for different things, so the sentence is selected
    from two independent facts: whether the failing commit itself landed, and
    whether the *group* had already committed other repositories before it.

    A commit that never ran, exited nonzero, or left ``HEAD`` where it found it
    wrote nothing. When it was also the group's first repository, nothing at
    all reached the history and "could not be committed" is exactly true.

    A commit whose head advanced *did* write the turn's intended path into the
    history and left residue behind it; telling the operator that work could
    not be committed sends them looking for changes that are already in ``git
    log``, and says nothing about the paths the relaunch's startup gate is
    about to refuse over. Which of the two happened is the commit's own
    classification (:data:`LANDED_COMMIT_STATUS_RESULTS`), never a second
    reading of the repository taken here.

    And a group spanning several repositories can commit some of them cleanly
    before a later one refuses. The group's verdict is still ``failed`` and the
    refusing commit still landed nothing, but the all-or-nothing sentence would
    deny commits that are already in ``git log`` — the same misreport the
    landed branch exists to prevent, one repository up. So a refusal that
    follows successful repositories names them, names the repository the group
    stopped on, and lets ``commit_group.successful_repositories`` carry the
    rest.

    The residue the probe recorded is appended wherever it exists, because
    those paths are the operator's next action. The landed branch points at the
    record instead when the probe named none — an undetermined target, or a
    tree that no longer held what the commit boundary saw. A pointer rather
    than silence: a landed commit with no named paths is the one case where the
    record knows more than the sentence does.
    """
    status_result = commit.get("status_result") if commit is not None else None
    if status_result not in LANDED_COMMIT_STATUS_RESULTS:
        committed = _committed_repository_labels(group)
        if not committed:
            return (
                f"the work retained by the {pause_reason} pause of "
                f"{session_label} could not be committed"
            )
        named = _named_with_overflow(
            committed,
            limit=MAX_NAMED_COMMITTED_REPOSITORIES,
            record="commit_group.successful_repositories",
        )
        failed = _failed_repository_label(group)
        partial = (
            f"the {pause_reason} pause of {session_label} committed the work "
            f"it retained in {named}, but the work it retained in "
            f"{failed} could not be committed"
            if failed is not None
            else (
                f"the {pause_reason} pause of {session_label} committed the "
                f"work it retained in {named}, but not all of it; see "
                "commit_group.remaining_aliases for what is still owed"
            )
        )
        clause = _residue_clause(residue)
        return partial if clause is None else f"{partial}; {clause}"
    landed = (
        f"the {pause_reason} pause of {session_label} committed the work it "
        "retained, but"
    )
    clause = _residue_clause(residue)
    if clause is None:
        return (
            f"{landed} the commit was recorded {status_result}; see "
            "paused_work_commit.residue for what the worktree still holds"
        )
    return f"{landed} {clause}"
