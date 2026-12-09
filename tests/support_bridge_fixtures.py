"""Shared helpers for the bridge-versus-corpus contract tests.

Loads the canonical Agent Mux contract corpus and builds the bridge sessions
that ``tests/test_asl_bridge_fixtures*.py`` measure against it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_session_loop import agent_mux_contract as contract
from agent_session_loop import (
    agent_mux_projection,
    bridge_projection,
    bridge_protocol,
    bridge_session,
)

ASL_TEST_SHARDS = ()

# The identifier the checked-in documents carry in place of the live one.
PLACEHOLDER_CONTRACT_SET_ID = "asl-amx-1.0000000000000000"

# Every key a client is allowed to see on a snapshot row, and on the body-free
# question projection nested in it. Written out rather than read from the schema
# so that widening the schema alone cannot silently widen what a row may carry.
ROW_KEYS = frozenset(
    {
        "action_token",
        "actions",
        "activity_label",
        "disabled_reasons",
        "harness",
        "label",
        "last_activity_at",
        "last_activity_source",
        "pause_reason",
        "phase",
        "plan_dir",
        "primary_state",
        "question",
        "recommended_action",
        "registry_digest",
        "repository_count",
        "row_id",
        "run_finished_at",
        "run_id",
        "run_started_at",
        "session_id",
        "urgency_group",
        "urgency_rank",
        "warnings",
        "workspace_root",
    }
)
QUESTION_KEYS = frozenset(
    {
        "asked_at",
        "context_kind",
        "hard_deadline",
        "last_lease_activity_at",
        "question_id",
        "question_ids",
        "session_id",
        "turn_index",
        "unanswered_count",
        "unsupervised_ceiling_seconds",
        "waiting_status",
    }
)


def schema() -> dict[str, Any]:
    return contract.load_schema(contract.COMPONENT_BRIDGE_PROTOCOL)


def capabilities() -> dict[str, Any]:
    manifest = contract.read_manifest()
    return contract.current_contract_set(manifest)["capabilities"]


def fixture(case: str, *, valid: bool = True) -> dict[str, Any]:
    """Return one checked-in bridge document by case name."""
    for path in contract.fixture_paths(contract.COMPONENT_BRIDGE_PROTOCOL, valid=valid):
        document = json.loads(path.read_text(encoding="utf-8"))
        if document["case"] == case:
            return document
    raise AssertionError(f"no {'valid' if valid else 'invalid'} fixture named {case!r}")


def resolved(document: Any) -> Any:
    """Substitute the live contract-set ID for the fixture placeholder."""
    if isinstance(document, dict):
        return {key: resolved(value) for key, value in document.items()}
    if isinstance(document, list):
        return [resolved(item) for item in document]
    if document == PLACEHOLDER_CONTRACT_SET_ID:
        return agent_mux_projection.CONTRACT_SET_ID
    return document


def problems(document: Any, root: str) -> list[str]:
    return sorted(
        violation.reason
        for violation in contract.validate_document(schema(), document, root=root)
    )


class _Clock:
    """A hand-advanced monotonic clock."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def session_over_an_empty_corpus(
    tmp: str,
) -> tuple[bridge_session.BridgeSession, list[dict[str, Any]], _Clock]:
    """A session whose projection is a real but empty walk the test can replace.

    The first snapshot is genuinely built, so the shape under test is the shape
    the bridge serves rather than one the test invented; later entries let a
    test move the corpus without racing a background projection.
    """
    plans_root = Path(tmp) / "plans"
    plans_root.mkdir()
    state_dir = Path(tmp) / "state"
    snapshots = [
        bridge_projection.build_runs_snapshot(
            state_dir=state_dir,
            plan_roots=(plans_root,),
            include_default_dirs=False,
        )
    ]
    clock = _Clock()
    session = bridge_session.BridgeSession(
        snapshot_builder=lambda: snapshots[-1],
        state_dir=state_dir,
        clock=clock,
    )
    return session, snapshots, clock


def request(
    session: bridge_session.BridgeSession,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    request_id: str = "req-1",
) -> dict[str, Any]:
    """Round-trip one request through the framing the wire actually uses."""
    frame: dict[str, Any] = {
        "type": "request",
        "protocol": bridge_protocol.PROTOCOL_VERSION,
        "id": request_id,
        "method": method,
    }
    if params is not None:
        frame["params"] = params
    response = session.handle_frame(bridge_protocol.encode_frame(frame).rstrip(b"\n"))
    assert response is not None
    return response
