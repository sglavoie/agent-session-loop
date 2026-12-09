"""Generated review and repair child sessions read from a plan snapshot."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from . import (
    plans_models,
    plans_session_ids,
    review,
    review_repair,
)


def _generated_review_statuses(
    snapshot: plans_models.PlanSnapshot,
) -> dict[str, plans_models.SessionStatus]:
    statuses: dict[str, plans_models.SessionStatus] = {}
    for session in snapshot.sessions:
        if not session.session_id.is_integer:
            continue
        try:
            body = session.path.read_text(encoding="utf-8")
        except OSError:
            continue
        if review.contains_review_session_marker(body):
            statuses[session.id] = session
    return statuses


def _generated_repair_statuses(
    snapshot: plans_models.PlanSnapshot,
) -> dict[str, dict[str, plans_models.SessionStatus]]:
    by_source: dict[str, dict[str, plans_models.SessionStatus]] = {}
    for session in snapshot.sessions:
        if session.session_id.is_integer:
            continue
        try:
            body = session.path.read_text(encoding="utf-8")
        except OSError:
            continue
        if not review_repair.contains_review_repair_session_marker(body):
            continue
        source_id = str(session.session_id.components[0])
        by_source.setdefault(source_id, {})[session.id] = session
    return by_source


def _repair_group_records_from_children(
    generated: Mapping[str, plans_models.SessionStatus],
) -> tuple[Mapping[str, Any], ...] | None:
    """Recover durable repair-group identity from generated child sessions."""
    if not generated:
        return None
    groups: list[Mapping[str, Any]] = []
    for session_id in sorted(
        generated, key=lambda item: plans_session_ids.parse_session_id(item).sort_key
    ):
        status = generated[session_id]
        try:
            text = status.path.read_text(encoding="utf-8")
        except OSError:
            return None
        repair_group = review_repair.repair_group_from_session_text(text)
        finding_match = re.search(
            r"(?m)^- Addresses [0-9]+ review finding\(s\): (.+)\.$", text
        )
        if repair_group is None or finding_match is None:
            return None
        groups.append(
            {
                "repair_group": repair_group,
                "repair_session_id": session_id,
                "finding_ids": [
                    item.strip()
                    for item in finding_match.group(1).split(",")
                    if item.strip()
                ],
            }
        )
    return tuple(groups)
