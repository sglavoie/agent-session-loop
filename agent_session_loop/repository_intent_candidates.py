"""Layer A of repository intent: pure extraction, one function per surface.

Each ``candidates_from_*`` function turns one declaration surface -- plan
prose, inline backtick spans, contract ``path``/``cwd`` fields, plan metadata,
execution roots, runner task-packet paths -- into :class:`IntentCandidate`
values that remember where they came from. Nothing here touches the
filesystem; :func:`repository_intent.resolve_intent` does that.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import repository_scope_targets
from .contract_models import fenced_line_flags
from .repository_intent import (
    IntentCandidate,
    RepositoryIntent,
    SourceSurface,
    deduplicate_candidates,
    resolve_intent,
)

#: Plan-document metadata fields whose value says where a plan *came from*
#: rather than naming anything it will touch. The document a plan was split
#: from is read-only by construction — the split and iterate skills refuse to
#: modify it — so the repository that happens to hold it is not evidence the
#: plan reaches two repositories. Operators routinely keep their source plans
#: in a versioned home directory, which would otherwise force a registry onto
#: every single-repository plan.
PROVENANCE_METADATA_FIELDS: tuple[str, ...] = ("Split from",)


_BACKTICK_RE = re.compile(r"`([^`\n]+)`")
_PROVENANCE_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s+)?\*\*(?:"
    + "|".join(re.escape(field) for field in PROVENANCE_METADATA_FIELDS)
    + r")\*\*\s*:",
    re.IGNORECASE,
)


def candidates_from_text(text: str) -> tuple[IntentCandidate, ...]:
    """Extract absolute and inline-backtick locations from plan prose.

    Fenced blocks hold illustrative snippets, so both scans skip them for the
    same reason :func:`repository_scope_targets.extract_path_targets` does.
    """
    candidates: list[IntentCandidate] = []
    for target in repository_scope_targets.extract_path_targets(text):
        if target.confidence != "hard" or target.kind != "prose":
            continue
        candidates.append(
            IntentCandidate(
                value=target.value, surface="absolute-path", line=target.line
            )
        )
    candidates.extend(_backtick_candidates(text))
    return deduplicate_candidates(candidates)


def candidates_from_plan_document(text: str) -> tuple[IntentCandidate, ...]:
    """Extract locations from a plan document, ignoring provenance metadata.

    ``manifest.md`` records the document a plan was split from. That pointer
    is where the plan came from, not somewhere it will write, so a plan whose
    source lives in an unrelated checkout must not read as reaching two
    repositories. Every other line is scanned exactly as
    :func:`candidates_from_text` scans it.
    """
    return candidates_from_text(_without_provenance_metadata(text))


def _without_provenance_metadata(text: str) -> str:
    """Blank provenance metadata lines, keeping every other line's number."""
    lines = text.splitlines()
    if not any(_PROVENANCE_LINE_RE.match(line) for line in lines):
        return text
    return "\n".join("" if _PROVENANCE_LINE_RE.match(line) else line for line in lines)


def _backtick_candidates(text: str) -> list[IntentCandidate]:
    candidates: list[IntentCandidate] = []
    lines = text.splitlines()
    for index, (line, fenced) in enumerate(
        zip(lines, fenced_line_flags(lines), strict=True), start=1
    ):
        if fenced:
            continue
        for span in _BACKTICK_RE.finditer(line):
            value = span.group(1).strip()
            # A span holding whitespace is a command or a prose phrase, not a
            # path. Everything else is decided by whether it resolves.
            if not value or any(character.isspace() for character in value):
                continue
            candidates.append(
                IntentCandidate(value=value, surface="backtick-path", line=index)
            )
    return candidates


def candidates_from_checks(
    checks: Iterable[Any], *, line: int = 0
) -> tuple[IntentCandidate, ...]:
    """Extract ``path`` and ``cwd`` locations from parsed contract checks."""
    candidates: list[IntentCandidate] = []
    for target in repository_scope_targets.targets_from_checks(checks, line=line):
        surface: SourceSurface = (
            "contract-cwd" if target.kind == "contract-cwd" else "contract-path"
        )
        candidates.append(
            IntentCandidate(value=target.value, surface=surface, line=target.line)
        )
    return deduplicate_candidates(candidates)


#: Which check field maps to which surface. Written down once, and annotated,
#: so the surface stays the `SourceSurface` the record declares instead of
#: widening to `str` on its way into `IntentCandidate`.
_CONTRACT_LOCATION_SURFACES: tuple[tuple[str, SourceSurface], ...] = (
    ("path", "contract-path"),
    ("cwd", "contract-cwd"),
)


def candidates_from_contract_payloads(
    contracts_by_id: Any,
) -> tuple[IntentCandidate, ...]:
    """Extract locations from a raw ``--contracts-file`` object.

    Contract targets never appear in plan prose, so a source-only scan cannot
    see them. They are also the strongest evidence available: a check ``path``
    is a location the session is required to produce.
    """
    if not isinstance(contracts_by_id, Mapping):
        return ()
    candidates: list[IntentCandidate] = []
    for contract in contracts_by_id.values():
        if not isinstance(contract, Mapping):
            continue
        verify = contract.get("verify")
        checks = (
            verify.get("checks")
            if isinstance(verify, Mapping)
            else contract.get("checks")
        )
        if not isinstance(checks, Sequence) or isinstance(checks, (str, bytes)):
            continue
        for check in checks:
            if not isinstance(check, Mapping):
                continue
            for field, surface in _CONTRACT_LOCATION_SURFACES:
                value = check.get(field)
                if isinstance(value, str) and value:
                    candidates.append(IntentCandidate(value=value, surface=surface))
    return deduplicate_candidates(candidates)


def candidates_from_plan_metadata(
    metadata: Any,
) -> tuple[IntentCandidate, ...]:
    """Extract the roots a prepared plan recorded in ``plan-metadata.json``."""
    if not isinstance(metadata, Mapping):
        return ()
    candidates: list[IntentCandidate] = []
    for field in ("cwd", "codebase_root", "workspace_root"):
        value = metadata.get(field)
        if isinstance(value, str) and value:
            candidates.append(IntentCandidate(value=value, surface="plan-metadata"))
    repositories = metadata.get("repositories")
    if isinstance(repositories, Sequence) and not isinstance(
        repositories, (str, bytes)
    ):
        for repository in repositories:
            if not isinstance(repository, Mapping):
                continue
            value = repository.get("root") or repository.get("path")
            if isinstance(value, str) and value:
                candidates.append(IntentCandidate(value=value, surface="plan-metadata"))
    return deduplicate_candidates(candidates)


def candidates_from_execution_roots(
    roots: Iterable[str | os.PathLike[str]],
) -> tuple[IntentCandidate, ...]:
    """Treat each root a run would launch from as a declared location."""
    return deduplicate_candidates(
        IntentCandidate(value=os.fspath(root), surface="execution-root")
        for root in roots
        if os.fspath(root)
    )


def candidates_from_task_packet(
    paths: Iterable[str | os.PathLike[str]],
) -> tuple[IntentCandidate, ...]:
    """Treat the artifact paths a task packet hands a worker as locations.

    These are normally runner-owned plan artifacts, which :func:`resolve_intent`
    exempts through ``exempt_roots``. They are extracted anyway so a packet
    that points a worker at a second repository is visible rather than
    invisible.
    """
    return deduplicate_candidates(
        IntentCandidate(value=os.fspath(path), surface="task-packet")
        for path in paths
        if os.fspath(path)
    )


def plan_intent(
    text: str,
    *,
    root: str | Path,
    contracts_by_id: Any = None,
    exempt_roots: Iterable[str | Path] = (),
    provenance_roots: Iterable[str | Path] = (),
) -> RepositoryIntent:
    """Resolve a source plan's intent, optionally including its contracts.

    Omitting ``contracts_by_id`` yields the source-only verdict ``asl split
    --check`` can reach without a contracts file; supplying it yields the
    contract-aware verdict ``asl split`` enforces.
    """
    candidates = list(candidates_from_text(text))
    candidates.extend(candidates_from_contract_payloads(contracts_by_id))
    return resolve_intent(
        candidates,
        root=root,
        exempt_roots=exempt_roots,
        provenance_roots=provenance_roots,
    )
