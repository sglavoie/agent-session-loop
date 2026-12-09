"""Draft an improvement proposal for one inbox issue, and stop there.

An issue in the assurance inbox says something about ASL is wrong. Turning that
into a change is a human decision, so this module produces exactly one artifact
— a Markdown proposal at the path the operator named — and nothing else. It
never splits a plan, prepares one, marks readiness, starts a loop, commits, or
runs any implementation command, and it imports none of the modules that could:
the chain from "an audit found something" to "ASL edited itself" is broken here
by what this module cannot reach, not by a rule someone has to remember.

The drafter runs under the same restricted read-only access profile the
supervisor audit uses, from a throwaway working directory, with read access to
the run directories holding the issue's evidence and to the ASL package and
skill trees it is reasoning about. Those roots are fingerprinted on both sides
of the turn, so a harness that wrote anything is refused rather than believed.

Validation happens before durability, and durability before the ledger. A reply
that is not a non-empty Markdown document carrying the five required sections is
refused outright; a valid one is created exclusively at the output path and
fullsynced; only then is ``improvement_plan_drafted`` appended. An existing
output path is refused before a harness is ever launched, so drafting twice
never silently overwrites the proposal a human is reading.
"""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from . import assurance_ledger as ledger
from . import assurance_models_artifacts, harnesses
from . import assurance_projection as projection
from .assurance_draft_evidence import (
    _mutated_roots,
    build_issue_brief,
    draft_read_roots,
    evidence_run_dirs,
    fingerprint_roots,
)
from .assurance_draft_models import (
    DEFAULT_DRAFT_TIMEOUT_SECONDS,
    REASON_HARNESS_FAILED,
    REASON_HARNESS_UNAVAILABLE,
    REASON_INPUT_ERROR,
    REASON_MUTATION_DETECTED,
    REASON_OUTPUT_EXISTS,
    REASON_OUTPUT_UNWRITABLE,
    REASON_RECORD_FAILED,
    REASON_TIMEOUT,
    REASON_UNKNOWN_ISSUE,
    DraftError,
    DraftResult,
)
from .assurance_draft_prompt import build_draft_prompt, validate_draft_markdown
from .assurance_models_inbox import ImprovementPlanDraft
from .assurance_models_primitives import (
    AssuranceError,
    parse_issue_id,
)
from .assurance_models_vocab import MAX_LOCATOR_CHARS
from .cli_parser_support import POSITIVE_INTEGER, flag_refusal
from .harnesses import HARNESS_NAMES


def _resolve_output(output_path: str | Path) -> Path:
    target = Path(output_path).expanduser()
    if not target.is_absolute():
        target = (Path.cwd() / target).resolve(strict=False)
    if len(str(target)) > MAX_LOCATOR_CHARS:
        raise DraftError(
            REASON_OUTPUT_UNWRITABLE,
            f"--output is {len(str(target))} characters, over the "
            f"{MAX_LOCATOR_CHARS}-character cap the ledger record can hold",
        )
    if target.exists() or target.is_symlink():
        raise DraftError(
            REASON_OUTPUT_EXISTS,
            f"{target} already exists; drafting never overwrites a proposal",
        )
    if not target.parent.is_dir():
        raise DraftError(
            REASON_OUTPUT_UNWRITABLE,
            f"the directory {target.parent} does not exist",
        )
    return target


def draft_improvement_plan(
    issue_id: str,
    *,
    harness: str,
    output_path: str | Path,
    harness_model: str | None = None,
    effort: str | None = None,
    timeout_seconds: int = DEFAULT_DRAFT_TIMEOUT_SECONDS,
    state_dir: str | Path | None = None,
    stream_callback: harnesses.StreamCallback | None = None,
    now: Callable[[], datetime] | None = None,
    _run_harness_fn: Callable[..., harnesses.HarnessResult] | None = None,
) -> DraftResult:
    """Draft one proposal for ``issue_id`` and record that it exists.

    Every refusal happens as early as it can be proven: an unusable request and
    an occupied output path cost no harness turn at all, and a mutation, a
    timeout, or a malformed reply is refused before anything is written. The
    ledger is appended only once the proposal is on disk and fullsynced, so a
    record always names a file a reader can open.
    """
    requested = parse_issue_id(issue_id)
    if harness not in HARNESS_NAMES:
        raise DraftError(
            REASON_INPUT_ERROR,
            f"--harness must be one of {', '.join(HARNESS_NAMES)}; got {harness!r}",
        )
    if timeout_seconds < 1:
        raise DraftError(
            REASON_INPUT_ERROR,
            flag_refusal("--timeout", POSITIVE_INTEGER, timeout_seconds),
        )
    target = _resolve_output(output_path)

    inbox = projection.read_projection(state_dir=state_dir)
    issue = inbox.issue(requested)
    if issue is None:
        raise DraftError(
            REASON_UNKNOWN_ISSUE, f"{requested} names no issue in the inbox"
        )

    unavailable = harnesses.audit_read_only_unavailable_reason(harness)
    if unavailable is not None:
        raise DraftError(
            REASON_HARNESS_UNAVAILABLE,
            f"{harness} cannot draft under the read-only profile: {unavailable}",
        )

    run_dirs = evidence_run_dirs(issue.run_ids, state_dir=state_dir)
    read_roots = draft_read_roots(run_dirs)
    brief = build_issue_brief(
        inbox, issue, requested_issue_id=requested, run_dirs=run_dirs
    )
    prompt = build_draft_prompt(brief, read_roots=read_roots)

    before = fingerprint_roots(read_roots)
    run_harness = harnesses.run_harness if _run_harness_fn is None else _run_harness_fn
    with tempfile.TemporaryDirectory(prefix="asl-draft-") as workdir:
        workdir_path = Path(workdir)
        try:
            result = run_harness(
                harness,
                cwd=workdir_path,
                plan_dir=None,
                prompt=prompt,
                unsafe_bypass=False,
                last_message_path=workdir_path / "last-message.txt",
                timeout=timeout_seconds,
                stream_callback=stream_callback,
                model=harness_model,
                effort=effort,
                access=harnesses.audit_read_only_access(read_roots),
            )
        except harnesses.HarnessError as error:
            raise DraftError(REASON_HARNESS_FAILED, str(error)) from error

    mutated = _mutated_roots(before, fingerprint_roots(read_roots))
    if mutated or target.exists():
        # Reported before the timeout and exit code, because a read-only turn
        # that changed something has already disproved the boundary the whole
        # draft rests on, whatever else it did.
        changed = list(mutated) + ([str(target)] if target.exists() else [])
        raise DraftError(
            REASON_MUTATION_DETECTED,
            f"{harness} ran under the read-only profile but "
            f"{', '.join(changed)} changed while it ran",
        )
    if result.timed_out:
        raise DraftError(
            REASON_TIMEOUT,
            f"{harness} did not answer within {timeout_seconds} seconds",
        )
    if result.returncode != 0:
        raise DraftError(
            REASON_HARNESS_FAILED,
            f"{harness} exited with code {result.returncode}",
        )

    document = validate_draft_markdown(result.last_message).encode("utf-8")
    try:
        assurance_models_artifacts.write_new_bytes(target, document)
    except AssuranceError as error:
        raise DraftError(
            REASON_OUTPUT_UNWRITABLE, f"could not write {target}: {error}"
        ) from error

    drafted_at = (datetime.now(UTC) if now is None else now()).isoformat()
    try:
        record = projection.record_improvement_plan_draft(
            ImprovementPlanDraft(
                issue_id=issue.issue_id,
                harness=harness,
                output_path=str(target),
                output_sha256=hashlib.sha256(document).hexdigest(),
                drafted_at=drafted_at,
                harness_model=harness_model,
            ),
            state_dir=state_dir,
        )
    except (
        projection.ProjectionError,
        ledger.LedgerError,
        AssuranceError,
        OSError,
    ) as error:
        # The proposal is already durable, so it is not deleted to make the
        # ledger look tidy: a validated document a human can read outranks a
        # history that never mentions it. Saying where it landed is what turns
        # the later ``output-exists`` refusal into an explanation.
        raise DraftError(
            getattr(error, "reason", REASON_RECORD_FAILED),
            f"the proposal was written to {target}, but recording it in the "
            f"ledger failed: {error}",
        ) from error
    draft = record.payload
    return DraftResult(
        requested_issue_id=requested,
        issue_id=draft.issue_id,
        harness=draft.harness,
        output_path=target,
        output_sha256=draft.output_sha256,
        drafted_at=draft.drafted_at,
        byte_count=len(document),
        seq=record.seq,
        harness_model=draft.harness_model,
        read_roots=read_roots,
        evidence_run_ids=tuple(path.name for path in run_dirs),
    )
