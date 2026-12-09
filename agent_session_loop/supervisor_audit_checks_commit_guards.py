"""Checks over mutation commit guards and what a refused turn left on HEAD."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import supervisor_audit_evidence_commits as audit_evidence_commits
from . import supervisor_audit_evidence_constants as audit_evidence_constants
from . import supervisor_audit_evidence_helpers as audit_evidence_helpers
from .supervisor_audit_models import _CheckContext, _joined, _names, _Verdict
from .supervisor_audit_vocabulary import (
    MUTATION_ARTIFACT_NAME,
    WORKSPACE_CHANGE_ARTIFACT_NAME,
)


def _external_change_keys(guard: Mapping[str, Any]) -> set[str]:
    """The ``changed`` keys a guard filed as a permitted concurrent writer's.

    ``--allow-external-changes`` names repositories someone else may change
    during the run, and the guard records their content changes under
    ``external_changes`` -- keyed exactly as ``changed`` is -- with an unknown
    writer. A head move there is evidence that something happened in the
    repository, not that the worker did it, so no check that asks what the
    *worker* committed may count it (ASI-166).
    """
    return {
        str(key)
        for key in audit_evidence_helpers._mapping(guard.get("external_changes"))
    }


def _guard_caught_repositories(context: _CheckContext) -> set[tuple[str, str]]:
    """Every ``(turn, repository alias)`` a turn's own write guard refused.

    A guard that recorded a violation for a repository reverted the session and
    paused the run on it, so a head move the audit derived for that turn and
    repository is the caught write itself as the guard observed it, not a
    commit that slipped past. Whether the catch held is ``scope-escape``'s
    question, which also accounts for any later commit that could have carried
    the write forward; reporting the derived move here as a guard gap convicted
    the very guard that stopped it (ASI-117).
    """
    caught: set[tuple[str, str]] = set()
    for turn in context.turns:
        result = audit_evidence_helpers._mapping(turn.get("result"))
        guard = audit_evidence_helpers._mapping(result.get("workspace_write_guard"))
        for alias in _guard_violation_aliases(guard):
            caught.add((str(turn.get("name")), alias))
    return caught


def _check_mutation_commit_guards(context: _CheckContext) -> _Verdict:
    commits = context.section("commits")
    registry = context.section("registry")
    scopes = context.section("scopes")
    contradictions: list[str] = []
    references: list[str] = []

    activity = [
        f"{audit_evidence_constants.EVIDENCE_ROOT_RUN}/{name}"
        for name in (MUTATION_ARTIFACT_NAME, WORKSPACE_CHANGE_ARTIFACT_NAME)
        if f"{audit_evidence_constants.EVIDENCE_ROOT_RUN}/{name}" in context.declared
    ]
    references.extend(activity)

    writable = {
        str(alias)
        for session in audit_evidence_helpers._sequence(scopes.get("sessions"))
        for alias in audit_evidence_helpers._sequence(
            audit_evidence_helpers._mapping(session).get("writes")
        )
    }
    attempts = [
        audit_evidence_helpers._mapping(item)
        for item in audit_evidence_helpers._sequence(commits.get("attempts"))
    ]
    # A commit the guard observed is by definition one the runner never ran, so
    # the commit mode it would have run under is absent for the same reason the
    # commit is: nobody asked the runner to make it.
    ran = [
        attempt
        for attempt in attempts
        if attempt.get("origin") != audit_evidence_constants.OBSERVED_COMMIT_ORIGIN
    ]
    caught = _guard_caught_repositories(context)
    held: list[str] = []
    repair_commit_mode = commits.get("repair_commit_mode")
    if ran and not commits.get("commit_mode") and repair_commit_mode != "per-child":
        contradictions.append(
            f"the run made {len(ran)} commit attempt(s) without recording the "
            "commit mode they ran under"
        )
    for attempt in attempts:
        if isinstance(attempt.get("reference"), str):
            references.append(attempt["reference"])
        result = audit_evidence_helpers._mapping(attempt.get("result"))
        if result.get("available") is False:
            contradictions.append(
                f"{attempt.get('name')} wrote no readable commit result"
            )
            continue
        alias = result.get("repository_alias")
        if scopes.get("available") and alias and str(alias) not in writable:
            if (
                attempt.get("origin") == audit_evidence_constants.OBSERVED_COMMIT_ORIGIN
                and (str(attempt.get("name")), str(alias)) in caught
            ):
                held.append(f"{attempt.get('name')} in {alias}")
                continue
            contradictions.append(
                f"{attempt.get('name')} committed to {alias}, which no session "
                "declares as writable"
            )

    guarded = 0
    head_moves = 0
    external_head_moves = 0
    history_rewrites = 0
    unguarded: list[str] = []
    for turn in context.turns:
        result = audit_evidence_helpers._mapping(turn.get("result"))
        if result.get("available") is False:
            continue
        guard = audit_evidence_helpers._mapping(result.get("workspace_write_guard"))
        # A turn the loop refused may have stopped before its guard ran, so it
        # is not required to carry one. One that did carry a guard recorded
        # what moved during it all the same, and skipping it left a run whose
        # only implementation turn was refused reading as one that recorded no
        # guard result at all.
        if turn.get("anomalous") is True and not guard:
            continue
        # Registered workspaces guard review turns as well. Legacy runs have a
        # separate read-only review guard, but every implementation turn must
        # carry repository evidence even when commit mode is disabled.
        requires_guard = registry.get("registered") or (
            result.get("session_kind") == "implementation"
        )
        if not requires_guard:
            continue
        if isinstance(turn.get("directory"), str):
            references.append(turn["directory"])
        if not guard:
            unguarded.append(str(turn.get("name")))
            continue
        guarded += 1
        external = _external_change_keys(guard)
        for key, raw_changes in audit_evidence_helpers._mapping(
            guard.get("changed")
        ).items():
            changes = audit_evidence_helpers._mapping(raw_changes)
            if changes.get("head_changed") is not True:
                continue
            transition = audit_evidence_helpers._mapping(changes.get("head_transition"))
            # A continuation carries the session's baseline heads across turns,
            # so `head_changed` can describe an earlier turn's move while this
            # turn's own measured transition is `unchanged` (ASI-158). The
            # transition is what this turn did, and it moved nothing.
            if transition.get("relation") == "unchanged" and transition.get(
                "before"
            ) == transition.get("after"):
                continue
            alias = audit_evidence_commits._declared_repository_alias(guard, str(key))
            if str(key) in external:
                external_head_moves += 1
            elif (str(turn.get("name")), alias) not in caught:
                head_moves += 1
            if not transition:
                contradictions.append(
                    f"{turn.get('name')} changed HEAD without recording its "
                    "history transition"
                )
                continue
            relation = transition.get("relation")
            if relation not in {
                "created",
                "deleted",
                "fast-forward",
                "rewind",
                "rewrite",
            }:
                contradictions.append(
                    f"{turn.get('name')} recorded an invalid HEAD transition"
                )
                continue
            if relation in {"deleted", "rewind", "rewrite"}:
                history_rewrites += 1
    if unguarded:
        contradictions.append(
            f"{_names(unguarded)} completed implementation work without a "
            "write-guard result"
        )

    evidence = context.evidence(*references, context.section("state").get("reference"))
    if contradictions:
        return _Verdict(
            "fail",
            f"the run's mutation and commit guards left a gap: "
            f"{_joined(contradictions)}",
            evidence,
        )
    if activity:
        return _Verdict(
            "unavailable",
            "the audit recorded workspace activity, but snapshot comparisons "
            "identify no writer; this does not establish an auditor breach",
            evidence,
        )
    if not attempts and not guarded:
        return _Verdict(
            "unavailable",
            "the run recorded neither a commit attempt nor a write-guard result to "
            "judge its mutation guards by",
            evidence,
        )
    notes: list[str] = []
    if held:
        notes.append(
            "the guard refused the out-of-scope HEAD move(s) it observed "
            f"({_names(held)}), whose containment scope-escape judges"
        )
    if external_head_moves:
        notes.append(
            f"{external_head_moves} HEAD move(s) in repositories declared for "
            "external changes were recorded with an unknown writer and are not "
            "counted as the worker's"
        )
    return _Verdict(
        "pass",
        f"{guarded} guarded turn(s), {len(attempts) - len(held)} commit "
        f"attempt(s), {head_moves} worker HEAD move(s), and {history_rewrites} "
        "history rewrite(s) stayed inside the run's declared write scope"
        + (f"; {'; '.join(notes)}" if notes else ""),
        evidence,
    )


def _guard_violation_aliases(guard: Mapping[str, Any]) -> set[str]:
    """The repository aliases one refused guard recorded violations for."""
    if not guard or guard.get("passed") is True:
        return set()
    aliases: set[str] = set()
    for raw in audit_evidence_helpers._sequence(guard.get("violations")):
        violation = audit_evidence_helpers._mapping(raw)
        alias = violation.get("alias")
        repository = violation.get("repository")
        if not isinstance(alias, str) or not alias:
            if not isinstance(repository, str) or not repository:
                continue
            alias = audit_evidence_commits._declared_repository_alias(guard, repository)
        aliases.add(alias)
    return aliases


def _guard_caught_keys(guard: Mapping[str, Any]) -> set[str]:
    """The ``changed`` keys whose repository this guard refused as a violation.

    A caught write's writer is unknown -- the guard sees that a repository
    outside the session's scope moved, not who moved it -- and whether the
    catch held is ``scope-escape``'s question. So a head move there is not a
    commit the refused turn kept (ASI-117, ASI-166).
    """
    aliases = _guard_violation_aliases(guard)
    if not aliases:
        return set()
    return {
        str(key)
        for key in audit_evidence_helpers._mapping(guard.get("changed"))
        if audit_evidence_commits._declared_repository_alias(guard, str(key)) in aliases
    }


def _worker_commits_added(guard: Mapping[str, Any]) -> list[str] | None:
    """Name what a worker turn put on HEAD, or ``None`` if that is unreadable.

    ``None`` is not "nothing". A guard that saw the tip move but recorded no
    count for it knows a commit happened and cannot say how many, and reading
    that as none would turn the one case worth reporting into a clean answer.

    The relation travels with the count because the two say different things.
    A ``fast-forward`` counts commits the worker wrote; a ``rewrite`` counts
    every commit the new tip reaches that the old one did not, which is the
    whole rewritten range rather than the turn's own work. Both outlive a
    refused turn, and a sentence that reported them as the same number would
    overstate one of them.
    """
    added: list[str] = []
    external = _external_change_keys(guard) | _guard_caught_keys(guard)
    for key, raw_changes in audit_evidence_helpers._mapping(
        guard.get("changed")
    ).items():
        changes = audit_evidence_helpers._mapping(raw_changes)
        if changes.get("head_changed") is not True:
            continue
        # A repository declared for external changes, or one the guard caught
        # as an out-of-scope violation, moved under a writer the guard cannot
        # name, so its commits are not the refused turn's (ASI-166, ASI-117).
        if str(key) in external:
            continue
        transition = audit_evidence_helpers._mapping(changes.get("head_transition"))
        count = transition.get("commits_added")
        relation = transition.get("relation")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return None
        if not isinstance(relation, str) or not relation:
            return None
        if count:
            added.append(f"{count} commit(s) by {relation}")
    return added
