"""The validate-then-repair loop of ``asl prepare``."""

from __future__ import annotations

from pathlib import Path

from . import harnesses, repository_intent
from .plans_errors import PlanError
from .prepare_contract_repair import (
    ContractRepairer,
    problem_signature,
    run_contract_repair,
)
from .prepare_corrections import CorrectionOutcome
from .prepare_models import (
    CONTRACT_PROBLEM_CATEGORY,
    CONTRACT_REPAIR_DECISION_CATEGORY,
    REPOSITORY_AMBIGUITY_ISSUE,
    PrepareValidation,
    RepositoryRegistryRequiredError,
)
from .prepare_results import (
    PREPARE_EXIT_REASON_REGISTRY_REQUIRED,
    PREPARE_EXIT_REASON_VALIDATION_FAILED,
    PREPARE_STAGE_REPAIR,
    PREPARE_STAGE_VALIDATION,
    PREPARE_STEP_FAILED,
    PREPARE_STEP_OK,
    PrepareBlocker,
    PrepareResult,
    PrepareStep,
)
from .prepare_run import PrepareRun
from .prepare_validation_stage import (
    _contract_problem_findings,
    _repository_ambiguity_findings,
    _run_validation_stage,
)
from .prepare_validator import ValidatorRunner


def run_validation_loop(
    run: PrepareRun,
    *,
    canonical_cwd: Path,
    validator: ValidatorRunner,
    repairer: ContractRepairer | None,
    repair_rounds: int,
    batch_size: int,
    validator_harness: str,
    validator_model: str | None,
    validator_effort: str | None,
    validator_jobs: int,
    validator_heartbeat: int,
) -> tuple[PrepareValidation, int, tuple[CorrectionOutcome, ...]] | PrepareResult:
    """Validate, repairing contract problems, until clean or a stage fails."""
    repair_round = 0
    previous_signature: frozenset[tuple[str, str]] | None = None
    while True:
        try:
            aggregate, newly_validated, corrections = _run_validation_stage(
                run.plan_dir,
                run.session_ids,
                codebase_root=str(canonical_cwd),
                validator=validator,
                batch_size=batch_size,
                validator_harness=validator_harness,
                validator_model=validator_model,
                validator_effort=validator_effort,
                validator_jobs=validator_jobs,
                validator_heartbeat=validator_heartbeat,
            )
        except RepositoryRegistryRequiredError as error:
            run.blockers.append(
                PrepareBlocker(
                    stage=PREPARE_STAGE_VALIDATION,
                    category=repository_intent.REASON_REPOSITORY_REGISTRY_REQUIRED,
                    message=str(error),
                )
            )
            run.steps.append(
                PrepareStep(PREPARE_STAGE_VALIDATION, PREPARE_STEP_FAILED, str(error))
            )
            return run.failed(PREPARE_EXIT_REASON_REGISTRY_REQUIRED)
        except (PlanError, harnesses.HarnessError) as error:
            run.blockers.append(
                PrepareBlocker(stage=PREPARE_STAGE_VALIDATION, message=str(error))
            )
            run.steps.append(
                PrepareStep(PREPARE_STAGE_VALIDATION, PREPARE_STEP_FAILED, str(error))
            )
            return run.failed(PREPARE_EXIT_REASON_VALIDATION_FAILED)
        ambiguity_findings = _repository_ambiguity_findings(aggregate)
        if ambiguity_findings:
            for session_id, issue in ambiguity_findings:
                run.blockers.append(
                    PrepareBlocker(
                        stage=PREPARE_STAGE_VALIDATION,
                        session_id=session_id,
                        category=REPOSITORY_AMBIGUITY_ISSUE,
                        message=issue.summary,
                    )
                )
            detail = (
                f"{len(ambiguity_findings)} ambiguous unqualified repository "
                "path claim(s) require plan correction"
            )
            run.steps.append(
                PrepareStep(PREPARE_STAGE_VALIDATION, PREPARE_STEP_FAILED, detail)
            )
            return run.failed(
                PREPARE_EXIT_REASON_VALIDATION_FAILED, corrections=corrections
            )
        contract_problem_findings = _contract_problem_findings(aggregate)
        if (
            contract_problem_findings
            and repairer is not None
            and repair_round < repair_rounds
        ):
            signature = problem_signature(contract_problem_findings)
            if signature != previous_signature:
                previous_signature = signature
                repair_round += 1
                try:
                    outcome = run_contract_repair(
                        run.plan_dir,
                        contract_problem_findings,
                        codebase_root=canonical_cwd,
                        round_number=repair_round,
                        repairer=repairer,
                    )
                except (PlanError, harnesses.HarnessError) as error:
                    run.steps.append(
                        PrepareStep(
                            PREPARE_STAGE_REPAIR,
                            PREPARE_STEP_FAILED,
                            f"round {repair_round}: {error}",
                        )
                    )
                else:
                    if outcome.needs_decision:
                        for decision in outcome.needs_decision:
                            run.blockers.append(
                                PrepareBlocker(
                                    stage=PREPARE_STAGE_REPAIR,
                                    session_id=decision.session_id,
                                    category=CONTRACT_REPAIR_DECISION_CATEGORY,
                                    message=decision.question,
                                )
                            )
                        run.steps.append(
                            PrepareStep(
                                PREPARE_STAGE_REPAIR,
                                PREPARE_STEP_FAILED,
                                (
                                    f"round {repair_round}: "
                                    f"{len(outcome.needs_decision)} problem(s) "
                                    "need the plan owner's decision"
                                ),
                            )
                        )
                        return run.failed(
                            PREPARE_EXIT_REASON_VALIDATION_FAILED,
                            corrections=corrections,
                        )
                    if outcome.changed_files:
                        run.steps.append(
                            PrepareStep(
                                PREPARE_STAGE_REPAIR,
                                PREPARE_STEP_OK,
                                (
                                    f"round {repair_round}: "
                                    f"{len(contract_problem_findings)} "
                                    "contract problem(s) answered by editing "
                                    + ", ".join(outcome.changed_files)
                                    + "; revalidating (the source plan is "
                                    "unchanged)"
                                ),
                            )
                        )
                        continue
                    run.steps.append(
                        PrepareStep(
                            PREPARE_STAGE_REPAIR,
                            PREPARE_STEP_FAILED,
                            f"round {repair_round}: the repair changed no file",
                        )
                    )
            else:
                run.steps.append(
                    PrepareStep(
                        PREPARE_STAGE_REPAIR,
                        PREPARE_STEP_FAILED,
                        "the same contract problems remained after the last repair",
                    )
                )
        if contract_problem_findings:
            for session_id, problem in contract_problem_findings:
                run.blockers.append(
                    PrepareBlocker(
                        stage=PREPARE_STAGE_VALIDATION,
                        session_id=session_id,
                        category=CONTRACT_PROBLEM_CATEGORY,
                        message=f"{problem.message}: {problem.suggested_fix}",
                    )
                )
            run.steps.append(
                PrepareStep(
                    PREPARE_STAGE_VALIDATION,
                    PREPARE_STEP_FAILED,
                    (
                        f"{len(contract_problem_findings)} completion-contract "
                        "problem(s) require repair and revalidation"
                    ),
                )
            )
            return run.failed(
                PREPARE_EXIT_REASON_VALIDATION_FAILED, corrections=corrections
            )
        break
    return aggregate, newly_validated, corrections
