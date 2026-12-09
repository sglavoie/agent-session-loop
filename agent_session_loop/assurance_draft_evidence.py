"""What the improvement-plan drafter may read, and how a mutation is proven."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import assurance_projection as projection
from . import state, state_plan_refs

#: Files hashed per read root when fingerprinting for mutation.
MAX_FINGERPRINT_FILES = 5000

#: Directory names never hashed: they are build products of this very process,
#: and a ``.pyc`` written while the drafter runs is not a mutation the drafter
#: caused.
_IGNORED_TREE_DIRS: frozenset[str] = frozenset({"__pycache__", ".git"})

# ---------------------------------------------------------------------------
# What the drafter is allowed to read
# ---------------------------------------------------------------------------


def package_root() -> Path:
    return Path(__file__).resolve().parent


def skills_root() -> Path:
    return package_root().parent / "skills"


def evidence_run_dirs(
    run_ids: Iterable[str], *, state_dir: str | Path | None = None
) -> tuple[Path, ...]:
    """Return the run directories holding the evidence an issue references.

    A run ID that names no directory contributes nothing rather than failing the
    draft: run directories are pruned long before the ledger history that points
    at them, and a proposal can still be written from the issue's own record.
    """
    found: list[Path] = []
    for run_id in run_ids:
        for location in state_plan_refs.find_run_locations(run_id, state_dir=state_dir):
            run_dir = location.state_dir / state.RUNS_DIR_NAME / run_id
            if run_dir.is_dir():
                found.append(run_dir.resolve())
    return tuple(dict.fromkeys(found))


def draft_read_roots(run_dirs: Sequence[Path]) -> tuple[Path, ...]:
    """The directories the drafter may read, evidence first.

    Nothing writable is ever among them: the output path is written by ASL after
    the turn is over, and the workspace the audited run touched is not here at
    all.
    """
    roots = [Path(item).resolve() for item in run_dirs]
    roots.append(package_root())
    skills = skills_root()
    if skills.is_dir():
        roots.append(skills)
    return tuple(dict.fromkeys(roots))


def _tree_digest(root: Path) -> str | None:
    """Hash a tree by relative path and content, never by mtime."""
    if not root.is_dir():
        return None
    paths: list[Path] = []
    for candidate in root.rglob("*"):
        if _IGNORED_TREE_DIRS.intersection(candidate.parts):
            continue
        if candidate.is_file():
            paths.append(candidate)
    ordered = sorted(paths, key=lambda item: item.relative_to(root).as_posix())
    digest = hashlib.sha256()
    for path in ordered[:MAX_FINGERPRINT_FILES]:
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        try:
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        except OSError:
            digest.update(b"\x00unreadable")
    return digest.hexdigest()


def fingerprint_roots(roots: Sequence[Path]) -> dict[str, str | None]:
    """Fingerprint every read root so a mutation can be proven, not assumed."""
    return {str(root): _tree_digest(root) for root in roots}


def _mutated_roots(
    before: Mapping[str, str | None], after: Mapping[str, str | None]
) -> tuple[str, ...]:
    return tuple(root for root, digest in before.items() if after.get(root) != digest)


# ---------------------------------------------------------------------------
# What the drafter is given to reason about
# ---------------------------------------------------------------------------


def build_issue_brief(
    inbox: projection.AssuranceProjection,
    issue: projection.Issue,
    *,
    requested_issue_id: str,
    run_dirs: Sequence[Path],
) -> dict[str, Any]:
    """Describe one canonical issue, its whole history, and its evidence.

    The brief is built from the ledger alone and names evidence by run directory
    and locator, so every claim the proposal makes can be traced back to a file
    a human can open.
    """
    finding = issue.finding
    directories = {path.name: str(path) for path in run_dirs}
    return {
        "requested_issue_id": requested_issue_id,
        "issue_id": issue.issue_id,
        "merged_from": list(issue.merged_from),
        "state": issue.state,
        "reopened_count": issue.reopened_count,
        "fingerprints": list(issue.fingerprints),
        "finding": {
            "schema_version": finding.schema_version,
            "category": finding.category,
            "component": finding.component,
            "invariant_key": finding.invariant_key,
            "lane": finding.lane,
            "severity": finding.severity,
            "summary": finding.summary,
            "recommendation": finding.recommendation,
            "evidence": list(finding.evidence),
            "localization": list(finding.localization),
        },
        "occurrences": [
            {
                "seq": occurrence.seq,
                "run_id": occurrence.run_id,
                "observed_at": occurrence.observed_at,
                "severity": occurrence.severity,
                "fingerprint": occurrence.fingerprint,
                "audit_artifact": occurrence.audit_artifact,
            }
            for occurrence in issue.occurrences
        ],
        "dispositions": [
            {
                "kind": item.kind,
                "result_state": item.result_state,
                "recorded_at": item.recorded_at,
                "note": item.note,
            }
            for item in issue.dispositions
        ],
        "existing_plans": [item.to_dict() for item in issue.plans],
        "runs": [_run_brief(inbox, run_id, directories) for run_id in issue.run_ids],
    }


def _run_brief(
    inbox: projection.AssuranceProjection,
    run_id: str,
    directories: Mapping[str, str],
) -> dict[str, Any]:
    audit = inbox.run(run_id)
    return {
        "run_id": run_id,
        "run_dir": directories.get(run_id),
        "state": None if audit is None else audit.state,
        "artifacts": (
            []
            if audit is None
            else [artifact.to_dict() for artifact in audit.summary.artifacts]
        ),
    }
