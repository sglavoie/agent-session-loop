"""The ``run_config`` block persisted in a run's state document."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from . import (
    readiness_gate,
    review_guard,
    run_inputs,
    run_prompts,
    run_selection,
    supervisor_audit,
    verification_models,
)


def _run_config_payload(
    args: argparse.Namespace,
    *,
    cwd: Path,
    commit_mode: str | None,
    verification_context: verification_models.VerificationContext | None = None,
) -> dict[str, Any]:
    """Snapshot the resolved run flags so ``asl run --resume`` can rehydrate.

    Keys are spelled as ``RUN_FLAG_SPEC`` dests so the resume overlay --
    ``_apply_resume_config``, which reads this block and is not part of this
    boundary -- can ``setattr`` a namespace by attribute name without any
    translation. That overlay skips any dest this block omits, silently, so
    every dest in ``_RESUME_OVERLAY_DESTS`` must have a key here or the flag it
    names is lost on resume; ``tests/test_asl_run_payloads.py`` pins the
    containment. This is the additive ``run_config`` block persisted at the top
    level of ``state.json``; it captures the flags that were
    previously invisible to a paused-run resume (``timeout``, ``max_sessions``,
    the resolved ``unsafe_bypass``, and the ``state_dir`` override) alongside the
    harness/model/effort selection that a default resume would otherwise reset
    to the ``codex`` defaults.
    """
    context = verification_context or verification_models.VerificationContext.legacy(
        cwd
    )
    return {
        "harness": args.harness,
        "harness_model": getattr(args, "harness_model", None),
        "spark": bool(getattr(args, "spark", False)),
        "review_harness": getattr(args, "review_harness", None),
        "review_harness_model": getattr(args, "review_harness_model", None),
        "effort": getattr(args, "effort", None),
        "timeout": getattr(args, "timeout", None),
        "max_sessions": getattr(args, "max_sessions", None),
        "max_pending_sessions": getattr(args, "max_pending_sessions", None),
        "max_repair_group_attempts": run_inputs._max_repair_group_attempts(args),
        "max_review_fix_cycles": run_inputs._max_review_fix_cycles(args),
        "max_review_fix_cycles_ceiling": run_inputs._max_review_fix_cycles_ceiling(
            args
        ),
        "review_guard_exclude": list(review_guard._review_guard_excludes(args)),
        "review_guard_include_ignored": review_guard._review_guard_include_ignored(
            args
        ),
        "allow_external_changes": sorted(
            set(getattr(args, "allow_external_changes", None) or ())
        ),
        "external_write_root": list(getattr(args, "external_write_root", None) or ()),
        "commit_mode": commit_mode,
        "repair_commit_mode": run_selection.REPAIR_COMMIT_MODE_PER_CHILD,
        "unsafe_bypass": run_selection._unsafe_bypass(args),
        "no_mailbox": run_selection._no_mailbox(args),
        "allow_not_loop_ready": readiness_gate._allow_not_loop_ready(args),
        "note": getattr(args, "note", None),
        "cwd": str(cwd),
        "state_dir_override": getattr(args, "state_dir", None),
        **supervisor_audit.config_from_namespace(args).to_run_config(),
        **run_prompts._workspace_payload_fields(context),
    }
