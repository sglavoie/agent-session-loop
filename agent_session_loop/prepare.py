"""End-to-end ``asl prepare`` orchestration.

:func:`prepare_plan` drives the autonomous pipeline: deterministic authoring
(:mod:`agent_session_loop.authoring_split`), validation through the validator
packets and fail-closed ingest, exact factual correction, baseline execution
(:mod:`agent_session_loop.baseline`), and a final ``--mark-loop-ready``
preflight through :mod:`agent_session_loop.preflight`.

The stages live in the ``prepare_*`` modules:

- ``prepare_models`` / ``prepare_parsing``: validator result schema and its
  fail-closed parser.
- ``prepare_packet``: bounded validator task packets.
- ``prepare_validation_cache`` / ``prepare_validation_store``: the per-session
  cache and the derived ``prepare-validation.json`` aggregate.
- ``prepare_expansion`` / ``prepare_corrections`` / ``prepare_expand_ingest``:
  ``session-<id>.expand.md`` rendering, exact factual corrections, and the
  atomic ``asl expand-ingest`` batch.
- ``prepare_validator`` / ``prepare_validation_support`` /
  ``prepare_validation_stage``: running validator workers and reusing cached
  results.
- ``prepare_structure`` / ``prepare_baseline`` / ``prepare_commands`` /
  ``prepare_rebind`` / ``prepare_results``: the remaining stages and records.
- ``prepare_run`` / ``prepare_repair_loop`` / ``prepare_finalize``: the shared
  run state, the validate-then-repair loop, and the baseline and preflight
  stages that close the run.
- ``prepare_cli``: argparse handlers and output rendering.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import (
    authoring_parse,
    authoring_source_models,
    plans_registry,
)
from .plans_errors import PlanError
from .plans_files import canonicalize_path, read_input_text
from .plans_snapshot import inspect_plan
from .prepare_commands import _format_resume_command
from .prepare_contract_repair import (
    DEFAULT_CONTRACT_REPAIR_ROUNDS,
    ContractRepairer,
    ContractRepairPacket,
    launch_contract_repair,
)
from .prepare_finalize import finish_prepare
from .prepare_models import (
    DEFAULT_VALIDATION_BATCH_SIZE,
    DEFAULT_VALIDATOR_HEARTBEAT_SECONDS,
    DEFAULT_VALIDATOR_JOBS,
    DEFAULT_VALIDATOR_TIMEOUT_SECONDS,
)
from .prepare_rebind import _prepare_workspace_rebind, _workspace_rebind_summary
from .prepare_repair_loop import run_validation_loop
from .prepare_results import (
    PREPARE_EXIT_REASON_NEEDS_PLAN_ITERATION,
    PREPARE_STAGE_AUTHORING,
    PREPARE_STAGE_STRUCTURE,
    PREPARE_STAGE_VALIDATION,
    PREPARE_STEP_FAILED,
    PREPARE_STEP_OK,
    PREPARE_STEP_SKIPPED,
    PrepareBlocker,
    PrepareResult,
    PrepareStep,
)
from .prepare_run import PrepareRun
from .prepare_structure import (
    _author_plan_directory,
    _structure_blockers,
)
from .prepare_validation_store import ensure_plan_metadata
from .prepare_validation_support import _positive_validator_control
from .prepare_validator import ValidatorRunner, _launch_validator
from .verification_models import VerificationContext


def prepare_plan(
    source: str | Path | None = None,
    *,
    cwd: str | Path,
    harness: str = "codex",
    harness_model: str | None = None,
    spark: bool = False,
    validator_harness: str = "codex",
    validator_model: str | None = None,
    validator_effort: str | None = None,
    validator_jobs: int = DEFAULT_VALIDATOR_JOBS,
    validator_timeout: int = DEFAULT_VALIDATOR_TIMEOUT_SECONDS,
    validator_heartbeat: int = DEFAULT_VALIDATOR_HEARTBEAT_SECONDS,
    review_harness: str | None = None,
    review_harness_model: str | None = None,
    base_dir: str | Path | None = None,
    force_new: bool = False,
    resume_plan_dir: str | Path | None = None,
    validator: ValidatorRunner | None = None,
    batch_size: int = DEFAULT_VALIDATION_BATCH_SIZE,
    unsafe_bypass: bool = True,
    state_dir: str | Path | None = None,
    rebind_workspace: bool = False,
    repair_rounds: int = DEFAULT_CONTRACT_REPAIR_ROUNDS,
    contract_repairer: ContractRepairer | None = None,
) -> PrepareResult:
    """Run the full preparation pipeline for one source plan (or resume one).

    Stages run strictly in order: structure gate, deterministic authoring,
    structured validation, exact factual correction, baseline execution, and
    the final ``--mark-loop-ready`` preflight. A source plan without at least
    two explicit session headings and complete per-session contracts returns
    ``needs-plan-iteration`` before any output directory is created. Any later
    failure preserves the authored directory as ``draft`` with structured
    blockers and a resumable ``asl prepare --resume`` command.

    ``resume_plan_dir`` reuses only cache entries whose complete per-session
    identity still matches, revalidates every stale session, and reuses
    baseline evidence whose repository fingerprint still matches — all against
    an existing split directory without creating another split.
    ``rebind_workspace`` is valid only with a registered resumed plan and
    delegates to an isolated full replacement pipeline whose successful
    artifacts publish through one transaction.
    """
    canonical_cwd = canonicalize_path(cwd)
    validator_jobs = _positive_validator_control(validator_jobs, name="validator jobs")
    validator_timeout = _positive_validator_control(
        validator_timeout, name="validator timeout"
    )
    validator_heartbeat = _positive_validator_control(
        validator_heartbeat, name="validator heartbeat"
    )
    if validator is None:

        def selected_validator(packet):
            return _launch_validator(
                validator_harness,
                packet,
                model=validator_model,
                effort=validator_effort,
                timeout=validator_timeout,
            )
    else:
        selected_validator = validator
    if repair_rounds < 0:
        raise PlanError("repair rounds must be zero or more")
    # The real repair harness pairs with the real validator. A caller that
    # injects its own validator drives validation itself, so repair then runs
    # only through a repairer it injects as well.
    selected_repairer: ContractRepairer | None
    if contract_repairer is not None:
        selected_repairer = contract_repairer
    elif validator is None:

        def selected_repairer(packet: ContractRepairPacket) -> object:
            return launch_contract_repair(
                validator_harness,
                packet,
                model=validator_model,
                effort=validator_effort,
                timeout=validator_timeout,
            )
    else:
        selected_repairer = None

    if rebind_workspace:
        if resume_plan_dir is None:
            raise PlanError("--rebind-workspace requires --resume")
        registry = plans_registry.read_repository_registry(resume_plan_dir)
        if registry is None:
            raise PlanError("--rebind-workspace requires a registered plan")
        return _prepare_workspace_rebind(
            resume_plan_dir,
            cwd=canonical_cwd,
            harness=harness,
            harness_model=harness_model,
            spark=spark,
            validator_harness=validator_harness,
            validator_model=validator_model,
            validator_effort=validator_effort,
            validator_jobs=validator_jobs,
            validator_heartbeat=validator_heartbeat,
            review_harness=review_harness,
            review_harness_model=review_harness_model,
            validator=selected_validator,
            batch_size=batch_size,
            unsafe_bypass=unsafe_bypass,
            validator_timeout=validator_timeout,
            state_dir=state_dir,
            prepare_staged=prepare_plan,
        )

    steps: list[PrepareStep] = []
    blockers: list[PrepareBlocker] = []

    if resume_plan_dir is None:
        if source is None:
            raise PlanError(
                "prepare requires a source plan file (or a resume plan directory)"
            )
        source_path = os.path.realpath(
            os.path.abspath(os.path.expanduser(os.fspath(source)))
        )
        text = read_input_text(source_path, label="source plan")

        parsed: authoring_source_models.ParsedPlan | None
        try:
            parsed = authoring_parse.parse_plan_document(text)
            structure_blockers, contracts_by_id = _structure_blockers(parsed)
        except PlanError as error:
            parsed = None
            structure_blockers = [
                PrepareBlocker(stage=PREPARE_STAGE_STRUCTURE, message=str(error))
            ]
            contracts_by_id = {}
        if structure_blockers:
            steps.append(
                PrepareStep(
                    PREPARE_STAGE_STRUCTURE,
                    PREPARE_STEP_FAILED,
                    (
                        "source plan is not preparation-ready; iterate on the "
                        "plan and rerun `asl prepare`"
                    ),
                )
            )
            return PrepareResult(
                ok=False,
                reason=PREPARE_EXIT_REASON_NEEDS_PLAN_ITERATION,
                plan_dir=None,
                source_path=source_path,
                session_ids=parsed.session_ids if parsed is not None else (),
                steps=tuple(steps),
                blockers=tuple(structure_blockers),
            )
        assert parsed is not None
        steps.append(
            PrepareStep(
                PREPARE_STAGE_STRUCTURE,
                PREPARE_STEP_OK,
                (
                    f"{len(parsed.sessions)} sessions with parseable "
                    "completion contracts"
                ),
            )
        )
        plan_dir = _author_plan_directory(
            source_path,
            text,
            parsed,
            contracts_by_id,
            base_dir=base_dir,
            force_new=force_new,
            harness=harness,
        )
        steps.append(
            PrepareStep(
                PREPARE_STAGE_AUTHORING,
                PREPARE_STEP_OK,
                f"split authored at {plan_dir}",
            )
        )
        session_ids = parsed.session_ids
    else:
        plan_dir = canonicalize_path(resume_plan_dir)
        source_path = None
        snapshot = inspect_plan(plan_dir)
        session_ids = tuple(status.id for status in snapshot.sessions)
        steps.append(
            PrepareStep(
                PREPARE_STAGE_STRUCTURE,
                PREPARE_STEP_SKIPPED,
                "resume mode: existing split directory reused",
            )
        )
        steps.append(
            PrepareStep(
                PREPARE_STAGE_AUTHORING,
                PREPARE_STEP_SKIPPED,
                "resume mode: no new split created",
            )
        )

    ensure_plan_metadata(plan_dir, canonical_cwd, defer_registered_binding=True)
    verification_context = VerificationContext.from_plan(plan_dir, canonical_cwd)
    workspace_summary = (
        _workspace_rebind_summary(
            verification_context.root,
            verification_context.workspace.registry,
            resolved=verification_context.workspace,
        )
        if verification_context.workspace is not None
        else None
    )

    resume_command = _format_resume_command(
        plan_dir,
        cwd=canonical_cwd,
        harness_name=harness,
        harness_model=harness_model,
        spark=spark,
        validator_harness=validator_harness,
        validator_model=validator_model,
        validator_effort=validator_effort,
        validator_jobs=validator_jobs,
        validator_timeout=validator_timeout,
        validator_heartbeat=validator_heartbeat,
        review_harness=review_harness,
        review_harness_model=review_harness_model,
        repair_rounds=(
            None if repair_rounds == DEFAULT_CONTRACT_REPAIR_ROUNDS else repair_rounds
        ),
    )

    run = PrepareRun(
        plan_dir=plan_dir,
        source_path=source_path,
        session_ids=session_ids,
        steps=steps,
        blockers=blockers,
        resume_command=resume_command,
        workspace_summary=workspace_summary,
    )

    loop_result = run_validation_loop(
        run,
        canonical_cwd=canonical_cwd,
        validator=selected_validator,
        repairer=selected_repairer,
        repair_rounds=repair_rounds,
        batch_size=batch_size,
        validator_harness=validator_harness,
        validator_model=validator_model,
        validator_effort=validator_effort,
        validator_jobs=validator_jobs,
        validator_heartbeat=validator_heartbeat,
    )
    if isinstance(loop_result, PrepareResult):
        return loop_result
    _aggregate, newly_validated, corrections = loop_result
    validation_detail = (
        f"{newly_validated} session(s) validated"
        if newly_validated
        else "all sessions reused from the validator cache; aggregate refreshed"
    )
    steps.append(
        PrepareStep(
            PREPARE_STAGE_VALIDATION,
            PREPARE_STEP_OK,
            f"{validation_detail}; expansions written",
        )
    )

    return finish_prepare(
        run,
        corrections=corrections,
        canonical_cwd=canonical_cwd,
        state_dir=state_dir,
        harness=harness,
        harness_model=harness_model,
        spark=spark,
        review_harness=review_harness,
        review_harness_model=review_harness_model,
    )
