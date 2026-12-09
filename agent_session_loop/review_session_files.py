"""Discovery and publication of a generated review session file.

:mod:`agent_session_loop.review_session_body` renders the markdown a reviewer
is handed; this module decides whether a review session must be authored at
all and, when it must, writes it. Reuse is the default: a pending generated
review keeps the body it was written with, and ``delta`` narrows a newly
written session only.

``ensure_generated_review_session`` writes ``session-<id>.md`` into the plan
directory when no pending generated review exists, and that write is the point
of the function — a review session that is not on disk is not a session the
loop can select. The session file and the manifest rows that count it are
published as one journaled ``authoring_transaction.PlanTransaction``.

Reuse never re-authors: ``ensure_generated_review_session`` returns
``(session, False)`` for a pending review it found, so a re-review's body is
stable across the cycles that look for it. Nothing here imports the runner.
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import (
    authoring_manifest,
    authoring_transaction,
    plans_discovery,
    plans_errors,
    plans_files,
    plans_handoff,
    plans_models,
    plans_session_ids,
    review_session_body,
    review_session_contract,
    workspaces,
)

MANIFEST_FILENAME = "manifest.md"


def find_pending_generated_review_session(
    plan_dir: str | Path,
) -> plans_models.SessionFile | None:
    """Return the first pending generated review session file, if any."""
    canonical_dir = plans_files.canonicalize_path(plan_dir)
    for session in plans_discovery.discover_session_files(canonical_dir):
        if not review_session_contract.is_generated_review_session_file(session.path):
            continue
        status = plans_handoff.read_session_status(session)
        if status.status == "pending":
            return session
    return None


def ensure_generated_review_session(
    plan_dir: str | Path,
    *,
    review_harness: str,
    delta: Mapping[str, Any] | None = None,
    workspace: workspaces.ResolvedWorkspace | None = None,
    review_bases: Sequence[Mapping[str, Any]] = (),
) -> tuple[plans_models.SessionFile, bool]:
    """Reuse a pending generated review session, or append a new one.

    Returns the canonical ``SessionFile`` and ``True`` when a new session file
    was written. The next top-level session id is one greater than the max
    first component across all existing session ids. ``delta`` narrows the
    scope of a newly written session only; a reused pending session keeps the
    body it was written with.
    """
    canonical_dir = plans_files.canonicalize_path(plan_dir)
    pending = find_pending_generated_review_session(canonical_dir)
    if pending is not None:
        return pending, False

    session_id = plans_discovery.next_top_level_session_id(canonical_dir)
    body = review_session_body.build_generated_review_session_body(
        session_id,
        review_harness=review_harness,
        plan_dir=canonical_dir,
        delta=delta,
        workspace=workspace,
        review_bases=review_bases,
    )
    target_path = canonical_dir / session_id.filename
    # The session file and the manifest rows that list it are published as one
    # journaled transaction, the way repair children are: a durable
    # ``review-session-created`` event names the file next, and a crash between
    # the two writes must not leave a session the manifest does not count.
    transaction = authoring_transaction.PlanTransaction(canonical_dir)
    transaction.stage(session_id.filename, body)
    manifest_text = _grown_manifest_text(canonical_dir, session_id)
    if manifest_text is not None:
        transaction.stage(MANIFEST_FILENAME, manifest_text)
    transaction.commit()
    return plans_models.SessionFile(session_id=session_id, path=target_path), True


def _grown_manifest_text(
    plan_dir: Path, session_id: plans_session_ids.SessionId
) -> str | None:
    """The manifest with a row and a count for one appended review session.

    Mirrors repair materialization: a manifest with no session-status table
    keeps its tables and only has ``**Sessions**: N`` refreshed, and ``None``
    means there is nothing to change (no manifest, or no line that moved).
    """
    manifest_path = plan_dir / MANIFEST_FILENAME
    try:
        manifest_text = manifest_path.read_text(encoding="utf-8")
    except OSError:
        return None
    grown = manifest_text
    with contextlib.suppress(plans_errors.PlanError):
        grown = authoring_manifest.add_manifest_session_row(
            grown,
            authoring_manifest.ManifestSession(
                session_id=session_id,
                title=review_session_body.GENERATED_REVIEW_TITLE,
                status="pending",
            ),
        )
    grown = authoring_manifest.replace_manifest_sessions_count(
        grown, len(plans_discovery.discover_session_files(plan_dir)) + 1
    )
    return grown if grown != manifest_text else None
