"""Cheap digests of the control-plane paths a turn could write to.

:mod:`external_write_evidence` judges which paths a turn wrote outside the
checkouts; this sibling owns the bounded digests it compares. Directories are
digested by shape (a sorted, capped listing of direct entries with sizes and
mtimes) and files by content only up to :data:`EXTERNAL_WRITE_DIGEST_MAX_BYTES`,
because the live state root measures in gigabytes and this pass runs on every
turn. :func:`_capture_external_write_digests` takes the pre-turn baseline over
the path set :func:`_external_control_plane_paths` expands from the roots that
:func:`_control_plane_digest_roots` and
:func:`_control_plane_shallow_digest_roots` name.

Durable records this boundary writes: none. Every function reads (``lstat``,
``scandir`` and bounded content hashes) and returns a payload. Nothing here
imports the runner.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import repository_intent, state, workspaces

#: A file larger than this is digested by size and mtime rather than by
#: content. The cap keeps the guard's cost bounded on a turn that names a
#: build artifact or a transcript; the classification, not the digest, is what
#: fails the guard closed.
EXTERNAL_WRITE_DIGEST_MAX_BYTES = 8 * 1024 * 1024

#: How many direct entries a directory digest covers, and how many rows any
#: one classification bucket reports before it is truncated to a count.
EXTERNAL_WRITE_MANIFEST_MAX_ENTRIES = 512


def _external_path_digest(path: Path) -> dict[str, Any]:
    """Digest one external path cheaply enough to run on every turn.

    A control-plane root is a directory ASL appends to constantly and may hold
    gigabytes of run transcripts, so a recursive content hash is not on the
    table -- the live state root measures in gigabytes. A directory is
    therefore digested by its *shape*: the bounded, sorted listing of its
    direct entries with each entry's size and mtime, which is exactly what
    moves when the runner appends a record to a store inside it. A file is
    digested by content up to :data:`EXTERNAL_WRITE_DIGEST_MAX_BYTES`, and by
    size and mtime beyond it.

    The directory form is deliberately shallow. It is evidence that a control
    plane root was or was not disturbed, not a commitment about every byte
    beneath it; a mutation nested deeper is caught by digesting the individual
    path the turn named, which is what the post-turn pass adds.
    """
    try:
        stat_result = path.lstat()
    except FileNotFoundError:
        return {"present": False}
    except OSError as error:
        return {"present": True, "unavailable": str(error)}
    record: dict[str, Any] = {
        "present": True,
        "mtime_ns": stat_result.st_mtime_ns,
        "size": stat_result.st_size,
    }
    if stat.S_ISDIR(stat_result.st_mode):
        record["kind"] = "directory"
        digest = hashlib.sha256()
        count = 0
        try:
            with os.scandir(path) as entries:
                rows = sorted((entry.name, entry) for entry in entries)
            for name, entry in rows:
                count += 1
                if count > EXTERNAL_WRITE_MANIFEST_MAX_ENTRIES:
                    continue
                child = entry.stat(follow_symlinks=False)
                digest.update(
                    f"{name}\0{stat.S_ISDIR(child.st_mode)}\0"
                    f"{child.st_size}\0{child.st_mtime_ns}\0".encode()
                )
        except OSError as error:
            record["unavailable"] = str(error)
            return record
        record["entry_count"] = count
        record["truncated"] = count > EXTERNAL_WRITE_MANIFEST_MAX_ENTRIES
        record["sha256"] = digest.hexdigest()
        return record
    if not stat.S_ISREG(stat_result.st_mode):
        record["kind"] = "other"
        return record
    record["kind"] = "file"
    if stat_result.st_size > EXTERNAL_WRITE_DIGEST_MAX_BYTES:
        record["truncated"] = True
        return record
    try:
        record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:
        record["unavailable"] = str(error)
    return record


def _external_control_plane_paths(
    roots: Sequence[Path],
    *,
    shallow_roots: Sequence[Path] = (),
) -> tuple[Path, ...]:
    """The bounded path set a pre-turn control-plane digest covers.

    Each root plus its direct entries: the roots catch a store appearing or
    disappearing, and the direct entries catch an append to a store the runner
    keeps at the top level, which a directory digest of the root alone would
    miss because appending to a file moves neither the parent's mtime nor its
    entry names.

    A ``shallow_root`` contributes only itself. That is the shape a root whose
    direct entries are other plans' state directories needs: its own directory
    digest already carries every child's name, size, and mtime -- enough to see
    a top-level store appended to or a sibling plan appearing -- while
    expanding it would digest every unrelated plan's directory on every turn.
    """
    paths: dict[Path, None] = {}
    for root in shallow_roots:
        paths[workspaces.canonicalize_filesystem_path(root)] = None
    for root in roots:
        canonical = workspaces.canonicalize_filesystem_path(root)
        paths[canonical] = None
        try:
            with os.scandir(canonical) as entries:
                names = sorted(entry.name for entry in entries)
        except OSError:
            # An absent or unreadable root is still digested as a root; the
            # digest itself records why it could not be read.
            continue
        for name in names[:EXTERNAL_WRITE_MANIFEST_MAX_ENTRIES]:
            paths[canonical / name] = None
    return tuple(paths)


def _capture_external_write_digests(
    roots: Sequence[Path],
    *,
    shallow_roots: Sequence[Path] = (),
) -> dict[str, dict[str, Any]]:
    """Digest the control-plane path set, keyed by canonical path."""
    return {
        repository_intent.redact_credentials(str(path)): _external_path_digest(path)
        for path in _external_control_plane_paths(roots, shallow_roots=shallow_roots)
    }


def _control_plane_digest_roots(
    plan_dir: Path,
    state_dir_arg: str | None,
    *,
    run_dir: Path | None = None,
) -> tuple[Path, ...]:
    """The control-plane trees digested entry by entry before and after a turn.

    Narrower than :func:`run_repository_intent._runner_owned_roots`, which also
    names the whole state root: this run's own plan directory, plan state
    directory, and run directory are where a permitted control-plane mutation
    usually lands, and each is small enough to expand. The state root itself is
    digested too, but shallowly -- see :func:`_control_plane_shallow_digest_roots`.
    """
    roots = [plan_dir, state.plan_state_dir(plan_dir, state_dir_arg)]
    if run_dir is not None:
        roots.append(run_dir)
    return tuple(roots)


def _control_plane_shallow_digest_roots(state_dir_arg: str | None) -> tuple[Path, ...]:
    """Control-plane roots digested by shape alone, never entry by entry.

    The state root is where ASL keeps the stores that belong to no single plan
    -- the assurance inbox above all, which is the *external audit store* a
    session was observed editing while its bound workspace stayed clean
    (ASI-19). Its own directory digest carries every direct child's name, size,
    and mtime, so an append to a top-level store or a new plan directory is
    visible without expanding it; expanding it would digest every unrelated
    plan's state directory on every turn, which is the cost that kept it out of
    :func:`_control_plane_digest_roots`.
    """
    return (state.state_root(state_dir_arg),)
