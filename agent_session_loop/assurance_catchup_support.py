"""Filesystem and ledger helpers for the assurance catch-up pass.

Holds the per-run claim, the archive of a dead runner's half-written audit
artifacts, and the generation watermark helpers. None of them needs the
pending-run records, so :mod:`agent_session_loop.assurance_catchup` imports this
module and never the reverse.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from . import assurance_projection as projection
from . import clock
from .assurance_models_vocab import ATTEMPT_DIR_PREFIX, CANONICAL_AUDIT_ARTIFACTS

#: Sidecar ``flock`` target that makes processing one run single-winner. It
#: lives in the run directory so two catch-up passes over the same state root
#: contend per run rather than globally.
CLAIM_FILE_NAME = "assurance-catchup.lock"

#: Where a dead runner's half-written audit artifacts are moved so the
#: re-audit can write the canonical names itself.
ABANDONED_AUDIT_ARCHIVE_PREFIX = "abandoned-audit-"


@contextmanager
def claim(run_dir: Path) -> Iterator[bool]:
    """Hold the exclusive claim on auditing one run, or yield ``False``.

    Nonblocking on purpose: losing the claim means another catch-up process is
    auditing this run right now, and an audit is a harness turn under a
    timeout, so waiting would stall the whole serial pass behind it.
    """
    fd: int | None = None
    held = False
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(run_dir / CLAIM_FILE_NAME, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        held = True
    except OSError:
        pass
    try:
        yield held
    finally:
        if fd is not None:
            if held:
                with suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def generation_watermark(inbox: projection.AssuranceProjection) -> str | None:
    """When the code these audits grade last changed, per the ledger itself.

    A resolution is the operator's statement that a defect is fixed, which is
    the only disposition that claims the code moved: dismissing an issue or
    accepting its risk both leave the behavior exactly as the audits found it.
    ``None`` when nothing has ever been resolved, which puts every record in the
    current generation rather than inventing a boundary.
    """
    resolved = [
        disposition.recorded_at
        for issue in inbox.issues
        for disposition in issue.dispositions
        if disposition.kind == "resolve"
    ]
    return max(resolved, key=moment, default=None)


def moment(timestamp: str) -> datetime:
    """Order two ledger timestamps by instant rather than by spelling."""
    # Always aware, so a hand-edited naive stamp cannot make ``max`` compare
    # naive with aware and raise.
    parsed = clock.parse_datetime(timestamp)
    return parsed if parsed is not None else datetime.min.replace(tzinfo=UTC)


def archive_abandoned_audit_artifacts(run_dir: Path) -> tuple[str, ...]:
    """Move a dead runner's half-written audit artifacts aside.

    The canonical writers create exclusively, so a run that died *after* its
    own audit began can never be re-audited in place: the bundle write raises
    "written exactly once", `audit_terminal_run` folds that into a pending
    summary, and catch-up reports an audit that wrote nothing. Renaming the
    leftovers into a numbered archive keeps them as evidence of the abandoned
    attempt — they are never deleted — while freeing the canonical names.

    Returns the archived names, empty when the run left nothing behind.
    """
    leftovers = [
        path
        for path in (
            [run_dir / name for name in CANONICAL_AUDIT_ARTIFACTS]
            + sorted(run_dir.glob(f"{ATTEMPT_DIR_PREFIX}*"))
        )
        if path.exists()
    ]
    if not leftovers:
        return ()
    index = 1
    while (archive := run_dir / f"{ABANDONED_AUDIT_ARCHIVE_PREFIX}{index}").exists():
        index += 1
    archive.mkdir(parents=True)
    for path in leftovers:
        path.rename(archive / path.name)
    return tuple(path.name for path in leftovers)


def unavailable_only(published: projection.RunAudit) -> bool:
    """Whether every audit published for a run says it could not be judged.

    Such a run has a ledger record but no verdict, so re-auditing it answers a
    question nobody has answered yet rather than re-grading one already
    settled. It is still only done for a run named by id: a bulk pass that
    re-audited these would re-grade old evidence against newer code, which is
    how catch-up reopens issues an operator resolved.
    """
    summaries = published.summaries or (published.summary,)
    return all(summary.state == "unavailable" for summary in summaries)
