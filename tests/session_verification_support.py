"""Shared constants and turn scaffolding for the session-verification tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from agent_session_loop import (
    handoff_correction,
    plans_snapshot,
    review_transitions,
    review_verdict_gate,
    run_persistence,
    run_reporting,
    session_verification,
    verification_transitions,
)
from tests.support import (
    write_plan,
)

#: The symbols this module took from the runner. The program's no-alias rule
#: says the runner keeps none of them behind, so a re-export added later to
#: rescue a stale patch target fails here rather than in review.
MOVED_FUNCTIONS = (
    "_enforce_review_verdict",
    "_enforce_session_verification",
    "_reinspect_after_revert",
    "_reinspect_after_plan_mutation",
)

#: Which module owns each moved function: the verdict gate has its own module,
#: and it reaches the re-read through `session_verification`.
OWNERS = {
    "_enforce_review_verdict": review_verdict_gate,
    "_enforce_session_verification": session_verification,
    "_reinspect_after_revert": session_verification,
    "_reinspect_after_plan_mutation": session_verification,
}

#: The two gates, which are the only functions here that take the seam and the
#: only ones that can refuse a turn.
ENFORCEMENT_FUNCTIONS = (
    "_enforce_review_verdict",
    "_enforce_session_verification",
)

#: The four constants the session file listed alongside the functions, mapped
#: to the transition module that owns each. This module defines none of them --
#: a second copy here would fork a repair budget the owners adjudicate against
#: theirs -- and since Session 38 retired the runner's re-export lines the
#: runner holds none of them either, so the owner is the only place to read one.
OWNED_CONSTANTS = {
    "MAX_VERIFICATION_REPAIR_ATTEMPTS": verification_transitions,
    "VERIFICATION_FINGERPRINT_PREFIX": verification_transitions,
    "MAX_REVIEW_VERDICT_REPAIR_ATTEMPTS": review_transitions,
    "REVIEW_VERDICT_FINGERPRINT_PREFIX": review_transitions,
}

#: The collaborator this boundary does not own -- supplied by
#: ``handoff_correction._append_handoff_note`` -- and the name this module
#: receives it under. It may not acquire a default: a refusal that silently
#: skipped the note would reopen a session without saying why.
SEAM_PARAMETERS = ("append_handoff_note",)

#: Every call this boundary could make that outlives the process. Anything a
#: function here learned to call that is not on this list is invisible to
#: :data:`DURABLE_WRITES` below, so the list is the first thing to extend when a
#: new record joins the boundary.
DURABLE_WRITE_NAMES = frozenset(
    {
        "append_event",
        "append_progress_entry",
        "mkdir",
        "rename",
        "replace",
        "rmdir",
        "touch",
        "unlink",
        "utime",
        "write_bytes",
        "write_json_file",
        "write_state",
        "write_text",
    }
)

#: Which module-level function writes directly, and what it writes. The
#: session-file revert belongs to `handoff_guards`, the rejection event to
#: `turn_execution_commit` and the pause event to `run_termination`, each of which owns
#: that write at its own boundary; what is left here is the turn result both
#: gates write under the mutex, the verdict gate's retry event, and the
#: verification gate's durable obligation for an all-clear with failed checks.
#: Stating it per function rather than as a flat prohibition is what makes a
#: *third* writer appearing here a test failure instead of a review catch.
DURABLE_WRITES: dict[str, frozenset[str]] = {
    "_enforce_review_verdict": frozenset({"write_json_file", "append_event"}),
    "_enforce_session_verification": frozenset({"write_json_file", "append_event"}),
}


class Turn:
    """One turn's worth of scaffolding for a gate driven against a real plan."""

    def __init__(self, tmp_dir: Path, *, contract: str | None = None) -> None:
        self.plan_dir = tmp_dir / "plan"
        write_plan(
            self.plan_dir,
            ("complete",),
            contracts_by_id=None if contract is None else {"1": contract},
        )
        self.event_path = tmp_dir / "events.jsonl"
        self.paths = {
            "result": tmp_dir / "result.json",
            "artifact_dir": tmp_dir / "artifacts",
        }
        self.payload: dict[str, Any] = {"run_id": "run-1"}
        self.turn_payload: dict[str, Any] = {}
        self.snapshot = plans_snapshot.inspect_plan(self.plan_dir)

    def enforce(self, *, allow_not_loop_ready: bool) -> bool:
        return session_verification._enforce_session_verification(
            event_path=self.event_path,
            payload=self.payload,
            persistence=run_persistence._RunPersistence(write_state=False),
            progress=cast(run_reporting._ProgressReporter, SimpleNamespace()),
            before=self.snapshot,
            after=self.snapshot,
            cwd=self.plan_dir,
            session_id="1",
            session_label="session 1",
            session_details={"session_id": "1"},
            allow_not_loop_ready=allow_not_loop_ready,
            turn_payload=self.turn_payload,
            paths=self.paths,
            plan_cache=plans_snapshot.PlanSnapshotCache(),
            append_handoff_note=handoff_correction._append_handoff_note,
            run_id="run-1",
            turn_index=1,
            total_sessions=1,
        )

    def status(self) -> str | None:
        for session in plans_snapshot.inspect_plan(self.plan_dir).sessions:
            if session.id == "1":
                return session.status
        return None

    def result(self) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            json.loads(self.paths["result"].read_text(encoding="utf-8")),
        )
