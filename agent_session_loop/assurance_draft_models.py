"""Constants, refusal reasons and result types for improvement-plan drafting."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import assurance_ledger as ledger
from . import assurance_projection as projection

#: Seconds granted to the single drafting turn. Drafting gets no retry: a
#: rejected reply is a refusal an operator sees, not a budget to spend twice.
DEFAULT_DRAFT_TIMEOUT_SECONDS = 600

#: The sections a proposal must carry, exactly once each. They are the shape a
#: human needs in order to decide, which is the only reason drafting exists.
REQUIRED_SECTIONS: tuple[str, ...] = (
    "Summary",
    "Problem and Evidence",
    "Proposed Changes",
    "Test Plan",
    "Assumptions",
)

#: Largest reply parsed into a proposal. A drafter answering with more than this
#: is not answering the contract, and parsing an unbounded reply is how
#: untrusted output starts costing memory instead of being rejected.
MAX_DRAFT_BYTES = 256 * 1024

REASON_INPUT_ERROR = "input-error"
REASON_UNKNOWN_ISSUE = projection.UNKNOWN_ISSUE
#: The named output already exists. Drafting never overwrites a proposal.
REASON_OUTPUT_EXISTS = "output-exists"
#: The output path cannot be created at all — no parent directory, no
#: permission, or a name the ledger record could not hold.
REASON_OUTPUT_UNWRITABLE = "output-unwritable"
#: The selected harness cannot run under the restricted read-only profile.
REASON_HARNESS_UNAVAILABLE = "harness-unavailable"
REASON_HARNESS_FAILED = "harness-failed"
REASON_TIMEOUT = "timeout"
#: The reply is not a non-empty Markdown proposal carrying the five sections.
REASON_MALFORMED_OUTPUT = "malformed-output"
#: Something under the read-only roots changed while the drafter ran.
REASON_MUTATION_DETECTED = "mutation-detected"
#: The proposal is on disk but the ledger would not accept the record of it.
REASON_RECORD_FAILED = ledger.ERROR_LEDGER_WRITE


class DraftError(Exception):
    """Raised when a drafting request is refused, carrying its reason token."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class DraftResult:
    """One drafted proposal: where it landed and what the ledger recorded."""

    requested_issue_id: str
    issue_id: str
    harness: str
    output_path: Path
    output_sha256: str
    drafted_at: str
    byte_count: int
    seq: int
    harness_model: str | None = None
    read_roots: tuple[Path, ...] = ()
    evidence_run_ids: tuple[str, ...] = ()

    @property
    def merged(self) -> bool:
        return self.requested_issue_id != self.issue_id
