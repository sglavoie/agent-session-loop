"""Size-cap shedding that bounds the audit evidence bundle."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from . import assurance_models_primitives, events
from .supervisor_audit_evidence_collector import _Collector
from .supervisor_audit_evidence_constants import (
    _LAST_SHED_EVENT_NAMES,
    _SHEDDABLE_MAILBOX_KINDS,
    MIN_PREVIEW_BYTES,
    REASON_SIZE_CAP,
    RECENT_TURN_COUNT,
)
from .supervisor_audit_evidence_failures import _guard_shows_failure
from .supervisor_audit_evidence_helpers import _sequence

_TURN_EVENTS = {
    "turn_started",
    events.TURN_EXECUTION_FINISHED_EVENT,
    events.VERIFICATION_FINISHED_EVENT,
    events.TURN_FINISHED_EVENT,
}


_COMPLETION_FIELDS = {
    "run_id",
    "turn_index",
    "session",
    "session_id",
    "result_path",
    "finished_at",
    "status_result",
    "returncode",
    "runner_status",
    "status_changes",
    "committed",
    "verification",
    "workspace_write_guard",
    "review_mutation_guard",
    "plan_artifact_guard",
    "after",
}


def _compact_turn_evidence(payload: dict[str, Any], collector: _Collector) -> None:
    """Keep each turn's outcome and packet before giving up entire turns."""

    def trim(row: Any, *keys: str) -> None:
        if isinstance(row, dict):
            removed = {key: row.pop(key) for key in keys if key in row}
            if removed:
                collector.omissions.record("turn_details", REASON_SIZE_CAP, removed)

    # The verification section shares the original dict until serialization.
    outcomes = {
        session["turn"]: session["verification"]
        for session in payload.get("verification", {}).get("sessions", [])
    }
    for turn in payload["turns"]:
        result = turn.get("result", {})
        outcome = result.get("verification")
        if isinstance(outcome, dict) and outcome == outcomes.get(turn.get("name")):
            result["verification"] = dict(outcome)
            trim(result["verification"], "checks", "recipe", "skipped_checks")
        for key in ("before", "after", "execution_after"):
            trim(result.get(key), "sessions")
        guard = result.get("workspace_write_guard")
        if (
            isinstance(guard, dict)
            and guard.get("passed") is True
            and not _guard_shows_failure(guard)
        ):
            trim(guard.get("external_writes"), "control_plane", "paths")

    for record in payload["events"]["records"]:
        if record.get("name") not in _TURN_EVENTS or record.get("priority") != 1:
            continue
        row = record["payload"]
        if record["name"] != events.TURN_FINISHED_EVENT:
            trim(
                row,
                "stdout_path",
                "stderr_path",
                "last_message_path",
                "stream_io",
                "spark_route",
                "artifact_dir",
                "last_activity_at",
            )
            continue
        trim(row, *(key for key in row if key not in _COMPLETION_FIELDS))
        trim(row.get("after"), "sessions")
        trim(row.get("verification"), "checks", "recipe", "skipped_checks")
        guard = row.get("workspace_write_guard")
        if (
            isinstance(guard, dict)
            and guard.get("passed") is True
            and not _guard_shows_failure(guard)
        ):
            trim(
                guard,
                *(
                    key
                    for key in guard
                    if key not in {"passed", "violations", "authorized_aliases"}
                ),
            )

    for outcome in outcomes.values():
        for check in _sequence(outcome.get("checks")):
            if isinstance(check, dict) and check.get("status") == "pass":
                trim(
                    check,
                    *(
                        key
                        for key, value in check.items()
                        if value is None or key.startswith(("stdout", "stderr"))
                    ),
                )
                trim(check.get("sweep"), "enumeration")

    commits = payload.get("commits", {})
    attempts = [item.get("result") for item in commits.get("attempts", [])]
    for commit in _sequence(commits.get("commits")):
        if commit in attempts:
            trim(
                commit,
                "argv",
                "head_before_result",
                "head_after_result",
                "stdout_path",
                "stderr_path",
            )


def _shed(
    payload: dict[str, Any],
    collector: _Collector,
    *,
    max_bytes: int,
) -> None:
    """Shrink the bundle to ``max_bytes``, giving up the least useful evidence first.

    Ordering is the whole point: heartbeat chatter goes before ordinary
    records, ordinary records before old healthy turns, and the terminal,
    failing, and guard evidence goes last, so a bundle that had to shed
    something still explains how the run ended.
    """
    records: list[dict[str, Any]] = payload["events"]["records"]
    messages: list[dict[str, Any]] = payload["mailbox"]["records"]
    turns: list[dict[str, Any]] = payload["turns"]
    protected = {
        id(turn)
        for turn in turns[-RECENT_TURN_COUNT:]
        + [t for t in turns if t.get("anomalous")]
    }

    def size() -> int:
        payload["omissions"] = collector.omissions.to_list()
        return len(assurance_models_primitives.canonical_json_bytes(payload))

    def drop_events(priority: int, batch: int, *, keep_turns: bool = False) -> bool:
        candidates = [
            index
            for index, record in enumerate(records)
            if record.get("priority") == priority
            and not (keep_turns and record.get("name") in _TURN_EVENTS)
        ]
        # Within a tier, the terminal and rejection records go last.
        candidates.sort(key=lambda i: records[i].get("name") in _LAST_SHED_EVENT_NAMES)
        ordinary = [i for i in candidates if records[i].get("name") != "turn_started"]
        doomed = sorted((ordinary or candidates)[:batch])
        for index in reversed(doomed):
            collector.omissions.record("events", REASON_SIZE_CAP, records[index])
            del records[index]
        return bool(doomed)

    def drop_mailbox(batch: int) -> bool:
        doomed = [
            index
            for index, message in enumerate(messages)
            if message.get("kind") in _SHEDDABLE_MAILBOX_KINDS
        ][:batch]
        for index in reversed(doomed):
            collector.omissions.record("mailbox", REASON_SIZE_CAP, messages[index])
            del messages[index]
        return bool(doomed)

    def drop_turn(only_unprotected: bool, batch: int) -> bool:
        doomed = [
            index
            for index, turn in enumerate(turns)
            if not (only_unprotected and id(turn) in protected)
        ][:batch]
        for index in reversed(doomed):
            collector.omissions.record(
                "turns", REASON_SIZE_CAP, turns[index].get("name")
            )
            del turns[index]
        return bool(doomed)

    steps: list[Callable[[int], bool | None]] = [
        lambda batch: collector.shrink_previews(
            MIN_PREVIEW_BYTES,
            only=[
                preview
                for turn in turns
                if id(turn) not in protected
                for preview in _turn_previews(turn)
            ],
        ),
        lambda batch: drop_events(2, batch),
        drop_mailbox,
        lambda batch: drop_events(1, batch, keep_turns=True),
        lambda batch: _compact_turn_evidence(payload, collector),
        lambda batch: collector.shrink_previews(MIN_PREVIEW_BYTES),
        lambda batch: collector.shrink_previews(0),
        lambda batch: drop_events(1, batch),
        lambda batch: drop_turn(True, batch),
        lambda batch: drop_events(0, batch),
        lambda batch: drop_turn(False, batch),
    ]
    # Batches grow geometrically so a log with thousands of records is bounded
    # in a logarithmic number of serializations rather than one per record.
    for step in steps:
        batch = 1
        while size() > max_bytes:
            if not step(batch):
                break
            batch = min(batch * 2, 4096)
        if size() <= max_bytes:
            return


def _turn_previews(turn: Mapping[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    logs = turn.get("logs")
    if isinstance(logs, Mapping):
        found.extend(item for item in logs.values() if isinstance(item, dict))
    last_message = turn.get("last_message")
    if isinstance(last_message, dict):
        found.append(last_message)
    return found
