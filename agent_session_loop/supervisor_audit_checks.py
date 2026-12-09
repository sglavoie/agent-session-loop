"""Deterministic checks over a supervisor audit's evidence bundle.

Reading the bundle is a separate job from collecting it. The deterministic
checks turn known failure modes into reproducible verdicts: each answers
``pass``, ``fail``, or ``unavailable`` under a stable invariant key and names
the evidence it read. Evidence a check needed but could not see is
``unavailable``, never ``pass``, so a shed log or an unwritten result file
reads as a gap in the audit rather than as a clean run.

The same rule runs the other way for a claim built on a record's *absence*. The
size cap sheds by usefulness, not at random, so the records it keeps are the
ones that read as evidence of a problem and the records it drops are often the
ones that would refute them. A check that infers a fault from a record it
cannot find must therefore ask whether the log was shed before it counts the
absence as evidence.

The checks read only the ``supervisor_audit_evidence_*`` modules; the agent
audit and the :mod:`.supervisor_audit` entry module read them. This module keeps
the runners over the registry in ``supervisor_audit_checks_registry``; the
checks live in the sibling ``supervisor_audit_checks_*`` modules, and the
shared vocabulary, models and
helpers in ``supervisor_audit_vocabulary``, ``supervisor_audit_models`` and
``supervisor_audit_commit_records``."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from . import assurance_models_findings, assurance_models_vocab
from . import supervisor_audit_evidence_models as audit_evidence_models
from .assurance_models_findings import Finding
from .supervisor_audit_checks_registry import CHECKS as _CHECKS
from .supervisor_audit_models import CheckSpec, _CheckContext, _detail
from .supervisor_audit_vocabulary import _STATUS_PRECEDENCE

#: Every deterministic check, in the order results are reported.
DETERMINISTIC_CHECK_SPECS: tuple[CheckSpec, ...] = tuple(spec for spec, _ in _CHECKS)


def run_deterministic_checks(
    bundle: audit_evidence_models.AuditInput | Mapping[str, Any],
) -> tuple[assurance_models_findings.DeterministicResult, ...]:
    """Judge one evidence bundle against every reproducible check.

    Each check answers ``pass``, ``fail``, or ``unavailable`` under a stable
    invariant key and names the evidence it read. Evidence a check needed but
    could not see yields ``unavailable``: an audit that cannot look is never
    the same thing as an audit that looked and found nothing.
    """
    payload = (
        bundle.payload
        if isinstance(bundle, audit_evidence_models.AuditInput)
        else bundle
    )
    context = _CheckContext(payload)
    return tuple(
        assurance_models_findings.DeterministicResult(
            check=spec.check,
            lane=spec.lane,
            status=verdict.status,
            invariant_key=spec.invariant_key,
            evidence=verdict.evidence,
            detail=_detail(verdict.detail),
        )
        for spec, verdict in ((spec, run(context)) for spec, run in _CHECKS)
    )


def findings_from_results(
    results: Iterable[assurance_models_findings.DeterministicResult],
) -> tuple[Finding, ...]:
    """Raise each failing check into a finding under the check's fingerprint."""
    specs = {spec.check: spec for spec in DETERMINISTIC_CHECK_SPECS}
    findings = []
    for result in results:
        spec = specs.get(result.check)
        if result.status != "fail" or spec is None:
            continue
        findings.append(
            Finding(
                category=spec.category,
                component=spec.component,
                invariant_key=spec.invariant_key,
                lane=spec.lane,
                severity=spec.severity,
                summary=result.detail or f"the {spec.check} check failed",
                recommendation=spec.recommendation,
                evidence=result.evidence,
            )
        )
    return tuple(findings)


def lane_rollup(
    results: Iterable[assurance_models_findings.DeterministicResult],
) -> dict[str, str]:
    """Reduce results to one status per rubric lane, keeping the worst.

    A lane no check reported on rolls up as ``unavailable`` rather than as
    ``pass``, so a gap in coverage reads as a gap.
    """
    worst: dict[str, str] = {}
    for result in results:
        current = worst.get(result.lane)
        if (
            current is None
            or _STATUS_PRECEDENCE[result.status] > _STATUS_PRECEDENCE[current]
        ):
            worst[result.lane] = result.status
    return {
        lane: worst.get(lane, "unavailable")
        for lane in assurance_models_vocab.RUBRIC_LANES
    }
