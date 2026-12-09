"""Rewrite a pending review session's scope from current Git evidence.

Owns the one durable rewrite of the review-delta boundary: the pending review
session's ``## Review scope`` section, plus the ``review-scope`` event that
accompanies it, appended through the caller's ``_RunPersistence`` handle.
"""

from __future__ import annotations

from pathlib import Path

from . import (
    durability,
    events,
    plans_files,
    plans_models,
    review_session_body,
    run_persistence,
    workspaces,
)
from .review_delta import _compute_review_delta_context
from .review_delta_registered import _compute_registered_review_delta_context


def _refresh_pending_review_scope(
    *,
    session: plans_models.SessionStatus,
    event_path: Path,
    plan_dir: Path,
    cwd: Path,
    workspace: workspaces.ResolvedWorkspace | None,
    run_id: str,
    persistence: run_persistence._RunPersistence,
) -> bool:
    """Re-derive a pending review session's scope, returning whether it moved.

    A pending delta review may have been written by an earlier run: its file
    list is static, and `git diff <base>` does not show untracked files, so an
    untracked file created since then would be invisible to the reviewer. The
    scope is therefore rebuilt from current Git evidence — widening to full
    whenever that evidence can no longer prove a narrower one — immediately
    before the session executes. Only the scope section is rewritten, so the
    session keeps its identity, version marker, and pending handoff.
    """
    # Edited as LF text and written back in the file's own line ending, so a
    # re-scope does not silently convert a CRLF session.
    text, line_ending = plans_files.read_text_and_line_ending(session.path)
    if review_session_body.REVIEW_SCOPE_HEADING not in text:
        return False
    if workspace is None:
        delta, fallback_reason = _compute_review_delta_context(
            event_path=event_path,
            plan_dir=plan_dir,
            cwd=cwd,
        )
    else:
        delta, fallback_reason = _compute_registered_review_delta_context(
            event_path=event_path,
            plan_dir=plan_dir,
            workspace=workspace,
        )
    rescoped = review_session_body.rescoped_review_session_body(text, delta)
    if rescoped is None or rescoped == text:
        return False
    durability.replace_text(
        session.path,
        plans_files.with_line_ending(rescoped, line_ending),
        sync_file=True,
        sync_parent=True,
    )
    persistence.append_event(
        event_path,
        events.REVIEW_SCOPE_EVENT,
        {
            "run_id": run_id,
            "session_id": session.id,
            "scope": (
                delta["mode"]
                if delta is not None
                else review_session_body.REVIEW_SCOPE_FULL
            ),
            "base_sha": (delta.get("base_sha") if delta is not None else None),
            **(
                {"repositories": delta.get("repositories")}
                if delta is not None and "repositories" in delta
                else {}
            ),
            "fallback_reason": fallback_reason,
            "refreshed": True,
        },
    )
    return True
