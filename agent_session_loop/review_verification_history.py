"""Durable records for broad checks still owed after an accepted review."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from . import events, repository_evidence

ACCEPTANCE_REASON = "all-clear-awaits-broad-checks"


def workspace_digest(snapshots: Mapping[str, Mapping[str, Any]]) -> str | None:
    """Bind replay to the Git evidence the review guard actually compared."""
    if not snapshots or any(
        not fingerprint.get("git")
        or repository_evidence.repository_evidence_unavailable(fingerprint)
        for fingerprint in snapshots.values()
    ):
        return None
    normalized = {
        root: repository_evidence.without_remote_tracking_refs(fingerprint)
        for root, fingerprint in snapshots.items()
    }
    return hashlib.sha256(json.dumps(normalized, sort_keys=True).encode()).hexdigest()


def acceptance_id(verification: Mapping[str, Any]) -> str | None:
    """Recognize an all-clear whose failed checks were left outstanding."""
    acceptance = verification.get("acceptance")
    if (
        isinstance(acceptance, Mapping)
        and verification.get("passed") is False
        and acceptance.get("accepted") is True
        and acceptance.get("reason") == ACCEPTANCE_REASON
        and isinstance(identity := acceptance.get("review_verification_id"), str)
        and identity
    ):
        return identity
    return None


def cycle_accepts_pending_review(
    cycle: Mapping[str, Any], pending: Mapping[str, Any]
) -> bool:
    """Require the cycle to identify the source review and its verified artifacts."""
    inputs = pending.get("inputs")
    return (
        isinstance(inputs, Mapping)
        and cycle.get("review_verification_id") == pending.get("id")
        and cycle.get("run_id") == pending.get("source_run_id")
        and cycle.get("review_session_id") == pending.get("session_id")
        and cycle.get("disposition") == "all-clear"
        and all(
            inputs.get(key) and cycle.get(key) == inputs[key]
            for key in ("review_artifact_sha256", "review_output_sha256")
        )
    )


def outstanding_review_verification(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Recover the latest obligation, applying only matching, ordered results."""
    outstanding: dict[str, Any] | None = None
    for record in records:
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        name = record.get("name")
        if name == events.REVIEW_CYCLE_EVENT and outstanding is not None:
            if (
                payload.get("disposition") == "all-clear"
                and payload.get("required_verification_passed") is True
            ):
                outstanding = None
            elif cycle_accepts_pending_review(payload, outstanding):
                outstanding["review_accepted"] = True
        if name != events.REVIEW_VERIFICATION_EVENT:
            continue
        if payload.get("status") == "pending":
            if (
                isinstance(payload.get("id"), str)
                and isinstance(payload.get("source_run_id"), str)
                and isinstance(payload.get("session_id"), str)
                and _check_names(payload.get("checks"))
            ):
                outstanding = {**payload, "review_accepted": False}
            continue
        if outstanding is None or payload.get("id") != outstanding["id"]:
            continue
        previous = _check_names(outstanding["checks"])
        if payload.get("requested_checks") != previous:
            continue
        status = payload.get("status")
        if (
            status == "passed"
            and outstanding["review_accepted"]
            and payload.get("checks") == []
        ):
            outstanding = None
        elif (
            status == "failed"
            and outstanding["review_accepted"]
            and (remaining := _check_names(payload.get("checks")))
        ):
            if set(remaining).issubset(previous):
                outstanding.update(
                    status=status,
                    checks=payload["checks"],
                    retry_run_id=payload.get("retry_run_id"),
                    retry_result_path=payload.get("retry_result_path"),
                )
        elif status in ("interrupted", "unavailable", "stale"):
            outstanding.update(status=status, retry_run_id=payload.get("retry_run_id"))
    return outstanding


def _check_names(entries: Any) -> list[str]:
    if not isinstance(entries, list):
        return []
    names: list[str] = []
    for entry in entries:
        name = entry.get("name") if isinstance(entry, Mapping) else None
        if not isinstance(name, str) or not name.startswith("broad:") or name in names:
            return []
        names.append(name)
    return names
