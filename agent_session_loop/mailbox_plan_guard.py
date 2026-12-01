"""Check the launch packet before returning control to a mailbox waiter."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import (
    control_signal,
    durability,
    events,
    mailbox_models,
    plans_content_hash,
    plans_errors,
    state,
    state_locks,
)

BASELINE_FIELD = "mailbox_plan_artifact_baseline"
BASELINE_NAME = "mailbox-plan-artifact-baseline.json"
REFUSAL_NAME = "mailbox-plan-artifact-refusal.json"
REFUSAL_FIELD = "mailbox_plan_artifact_refusal"
REASON = events.PAUSE_REASON_PLAN_ARTIFACT_TAMPERED


class WorkerReleaseRefused(mailbox_models.MailboxError):
    def __init__(self, detail: str, artifact_dir: Path) -> None:
        super().__init__(REASON, detail)
        self.artifact_dir = artifact_dir


def refusal(
    plan_dir: Path, session_id: str, before: Mapping[str, str]
) -> dict[str, Any] | None:
    """Capture the evidence at release, even if the plan is restored later."""
    try:
        after = plans_content_hash.session_artifact_digests(
            plan_dir, selected_session_id=session_id
        )
    except plans_errors.PlanError as error:
        return {"error": str(error)}
    changed = plans_content_hash.changed_session_artifacts(before, after)
    if not changed:
        return None
    return {"changed_artifacts": changed, "digests_after": after}


def refusal_detail(evidence: Mapping[str, Any]) -> str:
    if changed := evidence.get("changed_artifacts"):
        return "Protected session content changed while waiting: " + ", ".join(changed)
    return f"Could not check protected session content: {evidence['error']}"


def check_worker_release(plan_dir: Path, session_id: str, baseline: Path) -> None:
    """Withhold the answer and tell the runner to stop this exact turn."""
    refusal_path = baseline.with_name(REFUSAL_NAME)
    evidence = read_worker_refusal(refusal_path)
    if evidence is None:
        try:
            before = json.loads(baseline.read_text(encoding="utf-8"))
            if not isinstance(before, dict) or not all(
                isinstance(value, str) for value in before.values()
            ):
                raise ValueError("invalid launch digest record")
        except (OSError, ValueError) as error:
            evidence = {"error": str(error)}
        else:
            evidence = refusal(plan_dir, session_id, before)
        if evidence is None:
            return
        try:
            durability.write_json_file(refusal_path, evidence, durable=True)
        except OSError as error:
            raise mailbox_models.MailboxError(
                REASON, f"{refusal_detail(evidence)}. Could not notify runner: {error}"
            ) from error
    raise WorkerReleaseRefused(
        f"{refusal_detail(evidence)}. Stop work for operator preflight.",
        baseline.parent,
    )


def await_worker_stop(
    plan_dir: Path,
    state_dir: str | Path | None,
    artifact_dir: Path,
    lock_identity: tuple[int, str],
) -> None:
    """Keep the tool blocked until the runner has stopped the rejected turn."""
    control_signal.notify_runner(plan_dir, state_dir=state_dir)
    # A still-live worker will normally be killed with this command. A runner
    # that has lost its lock or already finalized cannot do that for us.
    result = artifact_dir / state.RESULT_FILE_NAME
    try:
        while not result.is_file():
            lock = state_locks.inspect_lock_info(plan_dir, state_dir)
            if (
                lock is None
                or not lock.active
                or (lock.pid, lock.created_at) != lock_identity
            ):
                return
            time.sleep(0.25)
    except OSError, plans_errors.PlanError, state.StateError:
        return


def read_worker_refusal(path: Path) -> dict[str, Any] | None:
    try:
        evidence = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if isinstance(evidence, dict) and (
        isinstance(evidence.get("error"), str)
        or (
            isinstance(evidence.get("changed_artifacts"), list)
            and evidence["changed_artifacts"]
            and all(isinstance(name, str) for name in evidence["changed_artifacts"])
        )
    ):
        return evidence
    return None
