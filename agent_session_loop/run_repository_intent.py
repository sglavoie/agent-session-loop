"""Repository-intent gates: which repositories a run and its task packets may reach."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import (
    contracts,
    plans_errors,
    plans_files,
    plans_models,
    plans_progress,
    plans_session_ids,
    preflight_footprint,
    repository_intent,
    repository_intent_candidates,
    repository_registration,
    state,
    verification_models,
    workspaces,
)
from .contract_models import fenced_line_flags


def _runner_owned_roots(
    plan_dir: Path,
    state_dir_arg: str | None,
    *,
    run_dir: Path | None = None,
) -> tuple[Path, ...]:
    """Trees ASL owns, which never count as a repository the run reaches.

    An operator may legitimately keep the plan directory, the state root, or a
    run directory inside an unrelated checkout. Those are the runner's own
    bookkeeping, not the work whose destination this gate decides.
    """
    roots = [plan_dir, state.state_root(state_dir_arg)]
    if run_dir is not None:
        roots.append(run_dir)
    return tuple(roots)


def _repository_intent_message(
    report: Mapping[str, Any],
    *,
    subject: str = "run",
    registration: repository_registration.RegistrationResult | None = None,
) -> str:
    """Name the conflicting roots. ``report`` is already credential-redacted.

    ``registration`` is the outcome of the migration the run gate applies
    before pausing; without it the message asks for the whole repair by hand.
    """
    git_roots = ", ".join(report.get("git_roots", ()))
    head = (
        f"{subject} reaches {report.get('git_root_count', 0)} git repositories "
        f"({git_roots}) but manifest.md declares no top-level `## Repositories` "
        "table"
    )
    if registration is not None and registration.status == "applied":
        commands = "; then: ".join(registration.next_commands)
        return (
            f"{head}; the registry was derived from disk and written into the "
            f"plan ({len(registration.files)} file(s) rewritten), so nothing is "
            f"left to hand-edit; run: {commands}"
        )
    if registration is not None and registration.status == "refused":
        return (
            f"{head}; the registry could not be derived automatically "
            f"({registration.missing_fact}: {registration.detail}); supply "
            "that fact, then declare the registry, give every session read and "
            "write repository scopes, and prepare the workspace before running "
            "this plan"
        )
    return (
        f"{head}; declare the registry, give every session read and write "
        "repository scopes, and prepare the workspace before running this plan"
    )


def _run_repository_intent_report(
    plan_dir: Path,
    context: verification_models.VerificationContext,
    *,
    state_dir_arg: str | None,
) -> dict[str, Any] | None:
    """Judge the repositories this run intends to reach, or ``None`` if one.

    This is the final authority: preflight can be skipped by a loop-ready
    short circuit and prepare can be skipped entirely by a legacy plan, so a
    run that never re-derives the verdict here has no gate at all. A registered
    workspace is exempt because its registry already names every repository.
    """
    if context.workspace is not None:
        return None
    _, report = preflight_footprint.plan_repository_intent(
        plan_dir,
        context.root,
        extra_exempt_roots=_runner_owned_roots(plan_dir, state_dir_arg),
    )
    return report


def _apply_repository_registry(
    snapshot: plans_models.PlanSnapshot,
    *,
    cwd: Path,
) -> tuple[repository_registration.RegistrationResult | None, str | None]:
    """Write the registry this gate refuses for, when that is still safe.

    Safety is the migration's own rule rather than a private one repeated
    here: a registry makes a completed handoff's unqualified ``Files
    modified`` entries illegal, so
    :func:`repository_registration.register_repositories` refuses a plan
    carrying one before writing a byte. The run pauses either way, because the
    rebind the migration names re-runs the prepare pipeline — a validator
    harness and fresh baselines — which is too large a side effect to trigger
    silently from a gate.
    """
    try:
        result = repository_registration.register_repositories(
            snapshot.plan_dir, cwd=cwd
        )
    except (plans_errors.PlanError, OSError) as error:
        return None, str(error)
    return result, None


def _task_packet_artifact_paths(
    plan_dir: Path,
    session_id: str,
    predecessor_id: str | None,
) -> tuple[Path, ...]:
    """Every artifact a task packet tells the worker to open and act on."""
    selected = plans_session_ids.parse_session_id(session_id)
    paths = [
        plan_dir / selected.filename,
        plan_dir / selected.expansion_filename,
        plan_dir / "context.md",
        plan_dir / plans_progress.PROGRESS_FILE_NAME,
    ]
    if predecessor_id is not None:
        paths.append(
            plan_dir / plans_session_ids.parse_session_id(predecessor_id).filename
        )
    return tuple(paths)


_EXTERNAL_DESTINATION = re.compile(
    r"^\s*(?:[-*] +)?(?:append [^\n`]{1,240} to|"
    r"maintain [^\n`]{1,240} at|write [^\n`]{1,240} to) "
    r"`((?:~/|/)[^`\n]+)`",
    re.IGNORECASE | re.MULTILINE,
)


def missing_external_destinations(
    plan_dir: Path, cwd: Path, authorized: Sequence[str]
) -> list[str]:
    """Check explicit context instructions, never incidental path mentions."""
    try:
        text = plans_files.read_input_text(
            plan_dir / "context.md", label="plan context"
        )
    except plans_errors.InputReadError:
        return []
    roots = (plan_dir, cwd, *(Path(root) for root in authorized))
    lines = text.splitlines()
    paths = {
        plans_files.canonicalize_path(match.group(1))
        for line, fenced in zip(lines, fenced_line_flags(lines), strict=True)
        if not fenced and (match := _EXTERNAL_DESTINATION.match(line))
    }
    return sorted(
        str(path)
        for path in paths
        if not any(path.is_relative_to(root) for root in roots)
    )


_PLAN_STORE_WRITES_RE = re.compile(
    r"\b(?:cross[- ]plan[- ]store|plan[- ]store)\s+writes?\b", re.IGNORECASE
)
_STATE_ROOT_ARGUMENT_RE = re.compile(
    r"--state-dir(?:\s*=\s*|\s+)(?:`([^`\n]+)`|\"([^\"\n]+)\"|'([^'\n]+)'|([^\s`,;]+))"
)


def _session_plan_store_state_root_report(
    plan_dir: Path,
    session_id: str,
    *,
    state_dir_arg: str | None,
    run_dir: Path,
) -> dict[str, Any] | None:
    """Refuse an explicit plan-store write requirement the guard cannot honor.

    Only the selected session's Done-when bullets declare this requirement.
    Flags quoted in examples, verification commands or historical handoffs
    are not configuration demands. This is deliberately not a prose write
    detector: a named external path can legitimately be read-only.

    The runner never supplies the missing override itself. Covering a broader
    state tree is an operator decision, and changing it also moves the run's
    own bookkeeping.
    """
    try:
        contract = contracts.read_completion_contract(plan_dir, session_id)
    except plans_errors.PlanError:
        # Missing/malformed contracts keep their existing verification gate;
        # this check must not turn a contract-repair turn into a config error.
        return None
    if contract is None:
        return None
    guard_roots = _runner_owned_roots(plan_dir, state_dir_arg, run_dir=run_dir)
    missing: set[str] = set()
    for requirement in contract.done_when:
        if _PLAN_STORE_WRITES_RE.search(requirement) is None:
            continue
        for match in _STATE_ROOT_ARGUMENT_RE.finditer(requirement):
            value = next(group for group in match.groups() if group is not None)
            # Never interpret shell variables or resolve a relative example
            # against ASL's own cwd. Only concrete filesystem roots bind this
            # check, including the operator's home-relative spelling.
            if not (value.startswith("/") or value.startswith("~/")):
                continue
            required_root = plans_files.canonicalize_path(value)
            if not any(
                workspaces.is_descendant(required_root, root, allow_equal=True)
                for root in guard_roots
            ):
                missing.add(str(required_root))
    if not missing:
        return None
    return {
        "session_id": session_id,
        "required_state_roots": sorted(missing),
        "effective_state_root": str(state.state_root(state_dir_arg)),
        "guard_roots": [str(root) for root in guard_roots],
        "source": (
            f"{plans_session_ids.parse_session_id(session_id).filename}"
            ":Completion Contract/Done when"
        ),
    }


def _task_packet_repository_intent_report(
    prompt: str,
    *,
    root: Path,
    artifact_paths: Sequence[Path],
    exempt_roots: Sequence[Path],
    provenance_roots: Sequence[Path] = (),
) -> dict[str, Any] | None:
    """Re-derive the verdict from what this turn actually hands the worker.

    The run-level gate judges the plan as split. A turn can carry more than
    that: expansion notes, shared context, a predecessor handoff, live mailbox
    guidance, an operator reply, and repair references all reach the worker
    through the rendered prompt or through the files it points at. Reading
    them here is what stops a location that no plan file declared from
    redirecting a legacy turn into a second repository.

    The artifacts read here are plan documents, so provenance metadata is
    filtered exactly as the plan-level scan filters it, and
    ``provenance_roots`` carries the declared source document forward. A turn
    quoting where the plan came from is not a turn that redirects anywhere.
    """
    candidates = list(
        repository_intent_candidates.candidates_from_plan_document(prompt)
    )
    candidates.extend(
        repository_intent_candidates.candidates_from_task_packet(artifact_paths)
    )
    for path in artifact_paths:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        candidates.extend(
            repository_intent_candidates.candidates_from_plan_document(text)
        )
    candidates.extend(
        repository_intent_candidates.candidates_from_execution_roots([root])
    )
    intent = repository_intent.resolve_intent(
        candidates,
        root=root,
        exempt_roots=exempt_roots,
        provenance_roots=provenance_roots,
    )
    if not intent.registry_required:
        return None
    return repository_intent.intent_report(intent)
