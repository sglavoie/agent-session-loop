"""What a generated review session is, and what it must prove to pass.

A review session is not written by a human and is not reviewed before it
runs: the runner materializes it, hands it to a harness, and then has to
decide whether what came back is a real verdict or merely a file in the
right place. This module owns both halves of that contract — recognizing a
generated review session, and authoring the gates that adjudicate one.

Three things live here together because they are one contract read from
three directions:

* **Recognition.** ``contains_review_session_marker``,
  ``is_generated_review_session_file``, and
  ``generated_review_session_version`` answer whether a session file is a
  generated review and which revision of the contract it was written
  against. The run loop branches on these before it selects a harness.
* **The rendered gates.** ``GENERATED_REVIEW_VERIFY_SOURCE`` and
  ``GENERATED_REVIEW_ARTIFACT_VERIFY_SOURCE`` (in
  :mod:`agent_session_loop.review_session_verify_source`) are executable text, run as
  ``python3 -c`` inside the plan directory where no package import is
  available. They are the only statement of the review contract that the
  reviewed session can actually execute, so they duplicate a structural
  subset of :mod:`agent_session_loop.review` on purpose rather than calling
  it.
* **Provenance.** ``_authenticated_generated_review_contract`` stamps
  ``generated_gate`` on exactly the checks re-rendered from this plan
  directory. Every field a rejection line carries is public, so the stamp is
  what separates "ASL's own gate rejected this" from "a contract author
  typed the same command".

This module writes no durable record. It returns payloads, contract
dataclasses, and Markdown; the caller decides what reaches disk. The one
mutation-shaped function, ``refreshed_generated_review_contract``, rewrites
a session file's text in memory and returns it.

Two invariants survive the move out of ``runner.py``:

* The two verifier sources are byte-for-byte what the runner emitted.
  ``tests/test_asl_review_session_contract.py`` pins both against fixtures
  captured from the pre-move runner, and pins the rendered gate recipe too,
  so a change that leaves the constants alone but alters the path
  substitutions still fails.
* Every rejection leaves through ``fail``, whose vocabulary is pinned equal
  to ``verification_diagnostics.GENERATED_GATE_REASONS`` by a test that extracts
  the rendered gate source.

Nothing here imports the runner. What the loop owns enters as a parameter:
the plan directory, the session ID, and the repository aliases.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import Any

from . import (
    contracts,
    plans_discovery,
    plans_errors,
    plans_handoff,
    plans_session_ids,
    review,
    review_session_verify_source,
    verification_transitions,
)


def contains_review_session_marker(text: str) -> bool:
    """Return True when a session file body carries the review marker."""
    return review.contains_review_session_marker(text)


def is_generated_review_session_file(path: str | Path) -> bool:
    """Return True when `path` is a session file marked as a generated review."""
    try:
        body = Path(path).read_text(encoding="utf-8")
    except OSError:
        return False
    return contains_review_session_marker(body)


def generated_review_session_version(path: str | Path) -> int | None:
    """Return the generated-review version of a session file, if any.

    ``None`` for unreadable files and files without a review marker; ``1``
    for legacy sessions carrying only the base marker; otherwise the integer
    from the versioned marker.
    """
    try:
        body = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    return review.review_session_marker_version(body)


def final_review_output_path(plan_dir: str | Path) -> Path:
    """Return the path where the final review output is written."""
    return review.final_review_output_path(plan_dir)


def final_review_artifact_path(plan_dir: str | Path) -> Path:
    """Return the path where the structured review artifact is written."""
    return review.final_review_artifact_path(plan_dir)


class ReviewVerdictError(ValueError):
    """Raised when ``final-review.md`` lacks a valid status verdict."""


def parse_review_verdict(text: str) -> dict[str, Any]:
    """Parse the required final review status line into a stable payload.

    Raising wrapper over the shared :func:`review.parse_review_verdict`
    grammar, preserved for existing importers; the run loop itself reads
    verdicts through :func:`review.load_review_verdict`.
    """
    payload = review.parse_review_verdict(text)
    if not payload["ok"]:
        raise ReviewVerdictError(payload["error"])
    return {
        "status_line": payload["status_line"],
        "outcome": payload["outcome"],
        "total_findings": payload["total_findings"],
        "findings_by_severity": payload["findings_by_severity"],
    }


def _broad_review_verification_checks(plan_dir: Path) -> list[dict[str, Any]]:
    """Every replayable gate the plan declares, as one deduplicated recipe.

    A repair session's contract covers only the findings it was created for, so
    an all-clear review that follows the last repair otherwise rests on nothing
    broader than the review's own artifact validators. Replaying the plan's
    gates over the workspace those repairs produced is what makes the all-clear
    a claim about the whole plan rather than about the last patch.

    Diagnostics are left out because they never decide whether verification
    passes, and each surviving check is renamed by its source session so two
    sessions cannot collide on a bare name.
    """
    collected: dict[tuple[Any, ...], dict[str, Any]] = {}
    for session in plans_discovery.discover_session_files(plan_dir):
        if is_generated_review_session_file(session.path):
            continue
        contract = contracts.read_completion_contract(plan_dir, session.session_id)
        if contract is None:
            continue
        for check in contract.verify.checks:
            if check.on_failure_of or not check.review_replay:
                continue
            payload = contracts.check_payload(check)
            # A baseline expectation describes what the check did before the
            # plan started, which says nothing about the workspace it is being
            # replayed against.
            payload.pop("baseline_expectation", None)
            payload.pop("review_replay", None)
            identity = (
                payload.get("repo"),
                payload["type"],
                tuple(payload.get("argv", ())),
                payload.get("cwd"),
                payload.get("path"),
                payload.get("pattern"),
            )
            if identity in collected:
                continue
            payload["name"] = (
                f"{verification_transitions.BROAD_REVIEW_CHECK_PREFIX}:"
                f"{session.session_id.value}:{payload['name']}"
            )
            collected[identity] = payload
    return list(collected.values())


def _generated_review_gate_payloads(
    *,
    plan_dir: Path,
    repository_aliases: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """The two artifact validators the runner writes into every review recipe.

    Split out from the full contract because provenance is re-derived from
    exactly this rendering: the checks that carry a failure diagnostic are the
    ones the runner authored, so authenticating them must not depend on the
    plan's replayed gates, which are authored elsewhere and change as sessions
    are added.
    """
    repository_alias = repository_aliases[0] if repository_aliases else None
    review_path = str(plan_dir / review.FINAL_REVIEW_FILENAME)
    artifact_path = str(plan_dir / review.FINAL_REVIEW_ARTIFACT_FILENAME)
    # These checks read plan artifacts, which live outside every repository.
    # Inlining their absolute paths keeps the command's own cwd at the bound
    # root instead of pointing it out of the tree the run may touch.
    verify_source = review_session_verify_source.GENERATED_REVIEW_VERIFY_SOURCE.replace(
        repr(review.FINAL_REVIEW_FILENAME), repr(review_path), 1
    )
    artifact_source = (
        review_session_verify_source.GENERATED_REVIEW_ARTIFACT_VERIFY_SOURCE.replace(
            repr(review.FINAL_REVIEW_FILENAME), repr(review_path), 1
        ).replace(repr(review.FINAL_REVIEW_ARTIFACT_FILENAME), repr(artifact_path), 1)
    )
    cwd = "."
    if repository_alias is not None:
        artifact_source = artifact_source.replace(
            f"EXPECTED_VERSION = {review.REVIEW_ARTIFACT_VERSION}",
            f"EXPECTED_VERSION = {review.REPOSITORY_AWARE_REVIEW_ARTIFACT_VERSION}",
            1,
        )
        aliases_literal = repr(tuple(repository_aliases))
        severity_predicate = (
            "    if finding['severity'] not in tally: "
            "fail('finding-severity-invalid', index=index, "
            "finding_id=finding.get('id'), severity=finding['severity'])"
        )
        artifact_source = artifact_source.replace(
            severity_predicate,
            "    aliases = " + aliases_literal + "\n"
            "    if finding.get('repo') not in aliases: "
            "fail('finding-repo-unknown', index=index, "
            "finding_id=finding.get('id'), repo=finding.get('repo'), "
            "aliases=list(aliases))\n"
            "    evidence = finding.get('evidence')\n"
            "    checks = finding.get('verification_checks')\n"
            "    if not isinstance(evidence, list) or not evidence: "
            "fail('finding-evidence-empty', index=index, "
            "finding_id=finding.get('id'))\n"
            "    if any(not isinstance(item, dict) or not any(\n"
            "        isinstance(item.get('path'), str) and "
            "item['path'].startswith(alias + ':') for alias in aliases\n"
            "    ) for item in evidence): fail('finding-evidence-unqualified', "
            "index=index, finding_id=finding.get('id'), "
            "aliases=list(aliases))\n"
            "    if not isinstance(checks, list) or not checks: "
            "fail('finding-verification-checks-empty', index=index, "
            "finding_id=finding.get('id'))\n"
            "    if any(not isinstance(item, dict) or item.get('repo') "
            "not in aliases for item in checks): "
            "fail('finding-verification-check-repo-unknown', index=index, "
            "finding_id=finding.get('id'), aliases=list(aliases))\n"
            + severity_predicate,
            1,
        )

    def command_check(name: str, source: str) -> dict[str, Any]:
        check: dict[str, Any] = {
            "type": "command",
            "name": name,
            "argv": ["python3", "-c", source],
            "cwd": cwd,
            "timeout_seconds": 60,
        }
        if repository_alias is not None:
            check["repo"] = repository_alias
        return check

    return [
        command_check("final-review-output-evidence-based", verify_source),
        command_check("final-review-artifact-consistent", artifact_source),
    ]


def _generated_review_contract_payload(
    session_id: plans_session_ids.SessionId,
    *,
    plan_dir: Path,
    repository_aliases: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "session": session_id.value,
        "checks": [
            *_generated_review_gate_payloads(
                plan_dir=plan_dir, repository_aliases=repository_aliases
            ),
            # The artifact validators supplement this gate rather than standing
            # in for it. They run first only because rejecting a malformed
            # review is cheap and replaying the plan's whole recipe is not.
            *_broad_review_verification_checks(plan_dir),
        ],
    }


def _gate_provenance_identity(
    name: str, argv: Sequence[str], cwd: str | None, repo: str | None
) -> tuple[Any, ...]:
    """What a check must reproduce exactly to be one the runner rendered."""
    return (name, tuple(argv), cwd, repo)


def _authenticated_generated_review_contract(
    contract: contracts.CompletionContract,
    *,
    plan_dir: Path,
    repository_aliases: Sequence[str] = (),
) -> contracts.CompletionContract:
    """Stamp generated-gate provenance on the review gates the runner rendered.

    A promoted failure diagnostic asserts that ASL's own review gate rejected
    an artifact, so the assertion has to rest on something no contract can say.
    Everything the rejection line carries is public — the marker literal, both
    gate names, every reason — and ``CommandCheck.name`` is whatever the
    contract's author typed, so a hand-authored command reproduces all of it.
    What it cannot reproduce is being generated here: the recipe is re-rendered
    from this plan directory and only a byte-identical command is stamped, and
    the stamp is a field the contract parser rejects, so it exists only for
    checks this function returns. The review session's own recipe is rewritten
    from the same rendering immediately before the turn runs, which is why the
    real gates always match.
    """
    expected = {
        _gate_provenance_identity(
            payload["name"], payload["argv"], payload.get("cwd"), payload.get("repo")
        )
        for payload in _generated_review_gate_payloads(
            plan_dir=plan_dir, repository_aliases=repository_aliases
        )
    }
    stamped = tuple(
        (
            dataclass_replace(check, generated_gate=True)
            if isinstance(check, contracts.CommandCheck)
            and _gate_provenance_identity(check.name, check.argv, check.cwd, check.repo)
            in expected
            else check
        )
        for check in contract.verify.checks
    )
    if stamped == contract.verify.checks:
        return contract
    return dataclass_replace(
        contract,
        verify=dataclass_replace(contract.verify, checks=stamped),
    )


def _generated_review_contract_section(
    session_id: plans_session_ids.SessionId,
    *,
    plan_dir: Path,
    repository_aliases: Sequence[str] = (),
) -> str:
    artifact_version = (
        review.REPOSITORY_AWARE_REVIEW_ARTIFACT_VERSION
        if repository_aliases
        else review.REVIEW_ARTIFACT_VERSION
    )
    contract_json = json.dumps(
        _generated_review_contract_payload(
            session_id,
            plan_dir=plan_dir,
            repository_aliases=repository_aliases,
        ),
        indent=2,
    )
    return "\n".join(
        [
            "## Completion Contract",
            "",
            "### Done when",
            "",
            (
                f"- `{review.FINAL_REVIEW_FILENAME}` exists in the plan directory and "
                "contains non-whitespace text, at least three distinct "
                "source/doc/test path-like references, and at least one "
                "review-oriented section heading, and ends with exactly one "
                "valid `Status:` verdict line."
            ),
            (
                f"- `{review.FINAL_REVIEW_ARTIFACT_FILENAME}` exists in the plan "
                "directory, parses as version "
                f"{artifact_version} "
                "JSON with complete findings, and agrees with the "
                f"`{review.FINAL_REVIEW_FILENAME}` status line on outcome and "
                "severity totals."
            ),
            "",
            "### Verify",
            "",
            "```json",
            contract_json,
            "```",
            "",
        ]
    )


def refreshed_generated_review_contract(
    text: str,
    session_id: plans_session_ids.SessionId,
    *,
    plan_dir: Path,
    repository_aliases: Sequence[str] = (),
) -> str:
    """Refresh only a pending generated review's marker and verify recipe."""
    expected_version = (
        review.REPOSITORY_AWARE_GENERATED_REVIEW_SESSION_VERSION
        if repository_aliases
        else review.GENERATED_REVIEW_SESSION_VERSION
    )
    marker = review.review_session_version_marker(expected_version)
    version_pattern = re.compile(
        r"<!--\s*asl:generated-review-session\s+version=[0-9]+\s*-->"
    )
    if version_pattern.search(text):
        refreshed = version_pattern.sub(marker, text, count=1)
    else:
        refreshed = text.replace(
            review.REVIEW_SESSION_MARKER,
            f"{review.REVIEW_SESSION_MARKER}\n{marker}",
            1,
        )

    # Headings are whole lines: a prior finding's title rendered into the scope
    # section, or a replayed check's pattern, may quote either one mid-line.
    contract_match = re.compile(
        rf"(?m)^{re.escape(contracts.COMPLETION_CONTRACT_HEADING)}[ \t]*$"
    ).search(refreshed)
    contract_at = contract_match.start() if contract_match is not None else -1
    handoff_match = re.compile(
        rf"(?m)^{re.escape(plans_handoff.HANDOFF_HEADING)}[ \t]*$"
    ).search(refreshed, contract_at + 1)
    handoff_at = handoff_match.start() if handoff_match is not None else -1
    if contract_at < 0 or handoff_at < 0:
        raise plans_errors.PlanError(
            "generated review is missing its Completion Contract or Handoff"
        )
    section = _generated_review_contract_section(
        session_id,
        plan_dir=plan_dir,
        repository_aliases=repository_aliases,
    )
    return refreshed[:contract_at] + section + refreshed[handoff_at:]
