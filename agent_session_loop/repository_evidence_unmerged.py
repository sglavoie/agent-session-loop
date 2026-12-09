"""Raw diff entries and unmerged-path conflict stages for repository evidence."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from . import (
    repository_evidence_git as evidence_git,
)
from . import (
    repository_evidence_nodes as evidence_nodes,
)

# During an unresolved merge `git diff --cached` lists each conflicted path as
# `U` and renders no patch for it, only a `* Unmerged path <path>` line ahead
# of the next section; its evidence is the conflict stages the index holds.
_UNMERGED_STATUS = "U"


class _RawDiffEntry(NamedTuple):
    """One ``--raw`` record: the destination mode, the status, and the path."""

    dst_mode: str
    status: str
    path: str


def _unmerged_stage_evidence(
    cwd: Path, entries: Sequence[_RawDiffEntry]
) -> dict[str, str]:
    """Return each unmerged path's conflict stages as ``ls-files -u`` lists them.

    Probed only when the index diff names an unmerged entry, so an ordinary
    capture pays nothing for it.
    """
    if not any(entry.status == _UNMERGED_STATUS for entry in entries):
        return {}
    argv = ["ls-files", "--unmerged", "--full-name", "-z", "--", ":(top)"]
    stages: dict[str, list[str]] = {}
    for record in evidence_nodes._listed_paths(
        evidence_git._review_guard_git_output(cwd, argv)
    ):
        meta, tab, rel = record.partition("\t")
        if not tab or not rel:
            raise evidence_git._ReviewGuardUnavailable(
                "unmerged-stages-malformed", argv
            )
        stages.setdefault(rel, []).append(meta)
    return {rel: "\n".join(sorted(metas)) for rel, metas in stages.items()}
