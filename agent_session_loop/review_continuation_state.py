"""Review cycle state and durable repair-scope reconstruction."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import (
    events,
    plans_models,
    plans_session_ids,
    plans_snapshot,
    review,
)
from .review_continuation_events import (
    _reopen_repeat_keys,
    read_review_events,
)
from .review_continuation_groups import (
    _cycle_source_id,
    _generated_repair_statuses,
    _generated_review_statuses,
    _reconciled_materialization_keys,
    _reopen_source_id,
    _review_id_for_cycle_position,
)
from .review_continuation_models import (
    REVIEW_CYCLE_DISPOSITION_ALL_CLEAR,
    ReviewEventRecord,
    _nonempty_str,
    _nonnegative_int,
    _string_tuple,
)
from .review_continuation_repair_scopes import (  # noqa: F401
    _DurableRepairScopes,
    _parse_session_id_or_none,
    _pending_repair_scope_gaps,
    _repair_groups_from_children,
    _repair_ids_for_source,
    _resplit_repair_children,
)


def _post_reopen_baseline_payload(
    records: tuple[ReviewEventRecord, ...],
    latest_cycle: Mapping[str, Any],
    generated_reviews: Mapping[str, plans_models.SessionStatus] | None = None,
) -> Mapping[str, Any] | None:
    """Return the later successful reopen whose evidence corrects a cycle.

    Only reopen records appended after ``latest_cycle`` can replace that
    cycle's baseline.  The last materialized reopen for the same or a newer
    source review wins; the newer-source case recovers an eventless review
    whose cycle record was lost.  Session-id ordering keeps an older reopen
    from affecting a newer review.  A lineage-less cycle uses its positional
    generated-review source when available.  If neither source can be
    reconstructed, the latest explicit reopen source wins by session-id order,
    with append order breaking ties.  The cycle-number fallback preserves
    legacy reopen records that lack a review session id.
    """

    source_id_text = _cycle_source_id(latest_cycle)
    source_id = _parse_session_id_or_none(source_id_text)
    positional_source_id: plans_session_ids.SessionId | None = None
    unresolved_source_reopen: (
        tuple[plans_session_ids.SessionId, Mapping[str, Any]] | None
    ) = None
    if source_id_text is None and generated_reviews:
        review_ids = sorted(
            generated_reviews,
            key=lambda item: plans_session_ids.parse_session_id(item).sort_key,
        )
        cycle_ordinal = (
            sum(
                1
                for record in records
                if record.name == events.REVIEW_CYCLE_EVENT
                and record.payload is not latest_cycle
            )
            + 1
        )
        positional_source_id = _parse_session_id_or_none(
            _review_id_for_cycle_position(
                latest_cycle,
                cycle_ordinal=cycle_ordinal,
                review_ids=review_ids,
            )
        )
    source_cycle = _nonnegative_int(latest_cycle.get("cycle"))
    for record in reversed(records):
        if record.name == events.REVIEW_CYCLE_EVENT and record.payload is latest_cycle:
            break
        if record.name != events.REVIEW_REPAIR_REOPENED_EVENT:
            continue
        if record.payload.get("materialized") is not True:
            continue
        reopen_source_id_text = _reopen_source_id(record.payload)
        reopen_source_id = _parse_session_id_or_none(reopen_source_id_text)
        if reopen_source_id_text is not None and reopen_source_id is None:
            continue
        if source_id_text is not None and source_id is None:
            continue
        if source_id is not None and reopen_source_id is not None:
            if reopen_source_id.sort_key < source_id.sort_key:
                continue
        elif source_id is None and reopen_source_id is not None:
            if (
                positional_source_id is not None
                and reopen_source_id.sort_key < positional_source_id.sort_key
            ):
                continue
            if positional_source_id is None:
                if (
                    unresolved_source_reopen is None
                    or reopen_source_id.sort_key > unresolved_source_reopen[0].sort_key
                ):
                    unresolved_source_reopen = (reopen_source_id, record.payload)
                continue
        elif source_cycle is not None:
            reopened_cycle = _nonnegative_int(record.payload.get("source_cycle"))
            if reopened_cycle != source_cycle:
                continue
        else:
            continue
        return record.payload
    if unresolved_source_reopen is not None:
        return unresolved_source_reopen[1]
    return None


def _latest_materialized_reopen_baseline_payload(
    records: tuple[ReviewEventRecord, ...],
) -> Mapping[str, Any] | None:
    """Return the durable reopen baseline without a cycle record.

    A crash after repair children are atomically written but before the first
    ``review_cycle`` append leaves no cycle record to associate with the
    recovered reopen.  In that zero-cycle history, use the highest valid
    source-review session as the baseline, with event order breaking ties.
    This keeps multiple recovered reopens independent of their append order.
    Legacy records without source lineage retain their newest-record fallback.
    """

    latest_source_reopen: (
        tuple[plans_session_ids.SessionId, Mapping[str, Any]] | None
    ) = None
    latest_legacy_reopen: Mapping[str, Any] | None = None
    for record in records:
        if (
            record.name != events.REVIEW_REPAIR_REOPENED_EVENT
            or record.payload.get("materialized") is not True
        ):
            continue
        source_id_text = _reopen_source_id(record.payload)
        source_id = _parse_session_id_or_none(source_id_text)
        if source_id_text is None:
            latest_legacy_reopen = record.payload
        elif source_id is not None and (
            latest_source_reopen is None
            or source_id.sort_key >= latest_source_reopen[0].sort_key
        ):
            latest_source_reopen = (source_id, record.payload)
    if latest_source_reopen is not None:
        return latest_source_reopen[1]
    return latest_legacy_reopen


def review_cycle_state(
    event_path: str | Path,
    snapshot_or_plan_dir: plans_models.PlanSnapshot | str | Path | None = None,
) -> dict[str, Any]:
    """Compute the cross-process state used for the next cycle record.

    Materialization accounting is by unique source review.  A legacy
    ``repairs-materialized`` event without source lineage still consumes one
    cycle, and a ``not-loop-ready`` record with repair ids consumes one too.
    When the current plan is available, generated repair children also consume
    a cycle even if their source event was lost in a materialize/record crash.
    """
    records = read_review_events(event_path)
    snapshot = (
        snapshot_or_plan_dir
        if isinstance(snapshot_or_plan_dir, plans_models.PlanSnapshot)
        else (
            plans_snapshot.inspect_plan(snapshot_or_plan_dir)
            if snapshot_or_plan_dir is not None
            else None
        )
    )
    generated_repairs = (
        _generated_repair_statuses(snapshot) if snapshot is not None else None
    )
    generated_reviews = (
        _generated_review_statuses(snapshot) if snapshot is not None else None
    )
    cycles = [
        record.payload for record in records if record.name == events.REVIEW_CYCLE_EVENT
    ]
    previous_fingerprints: tuple[str, ...] = ()
    previous_repeat_keys: tuple[str, ...] = ()
    if cycles:
        previous_fingerprints = _string_tuple(cycles[-1].get("fingerprints")) or ()
        previous_repeat_keys = _string_tuple(cycles[-1].get("repeat_keys")) or ()
        reopened = _post_reopen_baseline_payload(records, cycles[-1], generated_reviews)
    else:
        reopened = _latest_materialized_reopen_baseline_payload(records)
    if reopened is not None:
        reopened_fingerprints = _string_tuple(reopened.get("current_fingerprints"))
        if reopened_fingerprints is not None:
            previous_fingerprints = reopened_fingerprints
        reopened_repeat_keys = _reopen_repeat_keys(reopened)
        if reopened_repeat_keys is not None:
            previous_repeat_keys = reopened_repeat_keys
    return {
        "cycle": len(cycles) + 1,
        "repairs_materialized": len(
            _reconciled_materialization_keys(
                records, generated_repairs, generated_reviews
            )
        ),
        "previous_fingerprints": previous_fingerprints,
        "previous_repeat_keys": previous_repeat_keys,
    }


def _latest_source(
    cycles: list[Mapping[str, Any]],
    review_statuses: Mapping[str, plans_models.SessionStatus],
) -> tuple[str | None, Mapping[str, Any] | None]:
    latest_cycle = cycles[-1] if cycles else None
    cycle_source = _cycle_source_id(latest_cycle) if latest_cycle is not None else None
    completed_reviews = [
        status for status in review_statuses.values() if status.status == "complete"
    ]
    latest_generated = (
        max(completed_reviews, key=lambda item: item.session_id.sort_key)
        if completed_reviews
        else None
    )
    if latest_generated is None:
        return cycle_source, latest_cycle
    cycle_id = _parse_session_id_or_none(cycle_source)
    if cycle_id is None:
        explicit_matching = next(
            (
                cycle
                for cycle in reversed(cycles)
                if _cycle_source_id(cycle) == latest_generated.id
            ),
            None,
        )
        if explicit_matching is not None:
            return latest_generated.id, explicit_matching
        review_ids = [
            status.id
            for status in sorted(
                completed_reviews,
                key=lambda item: item.session_id.sort_key,
            )
        ]
        legacy_matching = next(
            (
                cycle
                for cycle_ordinal, cycle in reversed(tuple(enumerate(cycles, start=1)))
                if _parse_session_id_or_none(_cycle_source_id(cycle)) is None
                and _review_id_for_cycle_position(
                    cycle,
                    cycle_ordinal=cycle_ordinal,
                    review_ids=review_ids,
                )
                == latest_generated.id
            ),
            None,
        )
        return latest_generated.id, legacy_matching
    if latest_generated.session_id.sort_key > cycle_id.sort_key:
        matching = next(
            (
                cycle
                for cycle in reversed(cycles)
                if _cycle_source_id(cycle) == latest_generated.id
            ),
            None,
        )
        return latest_generated.id, matching
    return cycle_source, latest_cycle


def _selected_cap_from_events(
    records: tuple[ReviewEventRecord, ...],
) -> int | None:
    cap_keys = (
        "max_review_fix_cycles",
        "selected_max_review_fix_cycles",
        "new_max_review_fix_cycles",
        "after_max_review_fix_cycles",
    )
    for record in reversed(records):
        for key in cap_keys:
            cap = _nonnegative_int(record.payload.get(key))
            if cap is not None:
                return cap
    return None


def _selected_group_attempt_cap_from_history(
    records: tuple[ReviewEventRecord, ...],
    event_path: str | Path,
) -> int | None:
    for record in reversed(records):
        cap = _nonnegative_int(record.payload.get("max_repair_group_attempts"))
        if cap is not None:
            return cap

    state_path = Path(event_path).with_name(events.STATE_FILE_NAME)
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except OSError, ValueError, RecursionError:
        # ValueError covers both a torn document and bytes that are not UTF-8;
        # the decoder raises RecursionError for pathological nesting.
        return None
    if not isinstance(raw, dict):
        return None
    run_config = raw.get("run_config")
    if not isinstance(run_config, dict):
        return None
    return _nonnegative_int(run_config.get("max_repair_group_attempts"))


def _source_digests(
    cycle: Mapping[str, Any] | None,
) -> tuple[str | None, str | None]:
    if cycle is None:
        return None, None
    output_digest = _nonempty_str(cycle.get("review_output_sha256"))
    artifact_digest = _nonempty_str(cycle.get("review_artifact_sha256"))
    return output_digest, artifact_digest


def _eventless_review_disposition(
    plan_dir: Path, source_status: plans_models.SessionStatus
) -> str | None:
    """Recover a terminal disposition from a completed review's artifacts.

    A completed generated review can become durable before its ``review_cycle``
    event is appended.  In that crash window the persisted, validated verdict
    remains authoritative for an all-clear outcome.  Findings still flow
    through repair planning, which validates their full materializability.
    """
    try:
        body = source_status.path.read_text(encoding="utf-8")
    except OSError:
        return None
    version = review.review_session_marker_version(body)
    verdict = review.load_review_verdict(
        plan_dir,
        require_artifact=(
            version is None or version >= review.STRUCTURED_REVIEW_MIN_VERSION
        ),
    )
    if (
        verdict.get("ok") is True
        and verdict.get("outcome") == review.REVIEW_OUTCOME_ALL_CLEAR
    ):
        return REVIEW_CYCLE_DISPOSITION_ALL_CLEAR
    return None
