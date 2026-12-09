"""Metadata-only fleet inventory: which ASL runs exist, and which are eligible.

The overseer watches runs across projects, and the first thing it has to do is
find them. Finding a run is not the same as reading one. Authorization is
AgentMux's answer and it is asked per plan, so everything this boundary touches
*before* that answer arrives has to be minimal identity metadata: plan and run
identity, the repositories the run declared, its lifecycle timestamps, who owns
it, and whether it is paused. Project contents, harness transcripts, turn
records and review evidence all sit on the far side of that boundary and are
never opened here.

This is deliberately not built on the read-only stdio bridge.
:func:`agent_session_loop.bridge_projection.build_runs_snapshot` projects the
intervention queue: it builds a full ``plan_summary.build_plan_summary`` per
plan -- which reads turn records, last-message files and review artifacts -- and
it bounds the result at ``bridge_protocol.MAX_ROWS`` because a snapshot is a
frame on a wire that a human is about to look at. A fleet inventory is neither
of those things: it has to see *every* run in the corpus, and it has to see far
less of each one. So it walks
:func:`agent_session_loop.state.iter_plan_state_dirs` itself and opens exactly
two files per run -- ``state.json`` and ``lock.json`` -- neither of them
through a reader that reclaims, rewrites or deletes anything.

## The metadata the run lifecycle had to start publishing

Discovery can only stay metadata-only if the metadata is actually there. Two
facts it needs were published by no run before this module existed:

* ``paused_at`` -- *when* the pause happened. The overseer's invocation window
  covers eligible pauses from the previous 24 hours, and without this the only
  way to date a pause is to read the event log, which is precisely the read this
  boundary refuses. ``run_termination.set_pause`` is the run's single pause
  writer, so it is the single stamp site.
* ``discovery_contract_version`` -- which vocabulary the record speaks. Without
  it a missing field is ambiguous between "this ASL predates discovery" and
  "this observation was truncated", and those two must never be treated alike.
  The first is a legacy record, which stays ineligible; the second is missing
  evidence, which is never read as proof of anything.

Both are seeded by ``run_payloads._initial_payload``, so every run born after
this module publishes them, and a record that carries neither is honestly
old rather than merely quiet.

## What "eligible" means here, and what it does not

Eligible means *there is enough trustworthy identity to ask AgentMux about this
run*. It is never a grant, never a claim that the run is actionable, and never a
substitute for the authorization recheck that has to happen before any context
read, mutation or dispatch. A candidate becomes ineligible for exactly the
reasons in :data:`INELIGIBILITY_REASONS`, every one of which is a fact this
boundary can establish from identity metadata alone.

## Incomplete evidence is not a completed run

An absent, unreadable or malformed ``state.json`` is a gap in observation. It
says nothing at all about the run it failed to describe, so such a candidate
reports lifecycle ``unknown``, never ``finished``, and the inventory it belongs
to reports ``complete=False`` so a caller can tell a fleet it saw whole from one
it saw partly. The same rule decides the ordinary case: only an explicit
``run_finished_at`` makes a run ``finished``. A run with no recorded finish and
no live owner is ``unknown`` -- unproven, not over.

Durable records this boundary writes: **none**. Every read is observational,
including the lock: a stale lock file is classified and left exactly where it
was found.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from . import clock

#: Name of the contract a run record publishes for this boundary. Carried in
#: prose rather than in the record itself; the version below is the field.
DISCOVERY_CONTRACT = "asl_overseer_discovery"

#: The contract version this module speaks. A record naming a *higher* version
#: is refused rather than read optimistically: a newer runner may have changed
#: what an existing field means, and guessing wrong about identity is the one
#: error this boundary cannot recover from.
DISCOVERY_CONTRACT_VERSION = 1

#: The run-state key carrying :data:`DISCOVERY_CONTRACT_VERSION`. Seeded by
#: ``run_payloads._initial_payload``; its absence marks a legacy record.
DISCOVERY_VERSION_KEY = "discovery_contract_version"

#: The run-state key carrying the moment a run paused, stamped by
#: ``run_termination.set_pause``. ``None`` on a run that never paused.
PAUSED_AT_KEY = "paused_at"

#: How far back the overseer's invocation window reaches for an eligible pause,
#: per the shared requirement that it watches active runs, pauses from the
#: previous 24 hours, and newly started runs.
DEFAULT_PAUSE_WINDOW_SECONDS = 24 * 60 * 60

Lifecycle = Literal["running", "paused", "finished", "unknown"]

#: Every lifecycle a candidate can be in. ``unknown`` is load-bearing: it is
#: what an unobserved record and an unproven one both collapse to, and it is
#: never interchangeable with ``finished``.
LIFECYCLES: tuple[Lifecycle, ...] = ("running", "paused", "finished", "unknown")

Ineligibility = Literal[
    "record_unobserved",
    "legacy_record",
    "unsupported_contract",
    "plan_identity_missing",
    "plan_identity_mismatch",
    "run_identity_missing",
    "repositories_undeclared",
    "repository_declaration_malformed",
    "registry_digest_missing",
    "dry_run",
]

#: Every reason a candidate is not worth asking AgentMux about. Treat these as a
#: consumer contract: an operator surface and the authorization caller both read
#: them, so a spelling change is a contract change.
INELIGIBILITY_REASONS: tuple[Ineligibility, ...] = (
    "record_unobserved",
    "legacy_record",
    "unsupported_contract",
    "plan_identity_missing",
    "plan_identity_mismatch",
    "run_identity_missing",
    "repositories_undeclared",
    "repository_declaration_malformed",
    "registry_digest_missing",
    "dry_run",
)


@dataclass(frozen=True)
class RepositoryDeclaration:
    """One repository a run declared it participates in.

    The alias is the plan's own vocabulary and ``resolved_root`` is the path on
    this host, which is the pair an authorization request is keyed by. Both are
    required: a declaration missing either names a repository nothing can be
    asked about.
    """

    alias: str
    path: str
    origin: str
    resolved_root: str


@dataclass(frozen=True)
class Ownership:
    """Who holds a run's lock, as far as this host can honestly tell.

    ``alive`` is deliberately three-valued. ``None`` is not "dead": a lock with
    no pid, and a lock recorded on another host, are both cases where nothing
    observable here says anything about the owner. Collapsing that to ``False``
    is how a live run on another machine gets treated as abandoned.
    """

    lock_present: bool
    pid: int | None
    hostname: str | None
    process_start: str | None
    foreign_host: bool
    alive: bool | None

    @classmethod
    def unowned(cls) -> Ownership:
        """Ownership for a run with no lock file at all."""
        return cls(
            lock_present=False,
            pid=None,
            hostname=None,
            process_start=None,
            foreign_host=False,
            alive=None,
        )


@dataclass(frozen=True)
class Candidate:
    """One run in the corpus, described by identity metadata alone.

    ``ineligible_reasons`` is the full set, not the first hit: a legacy record
    typically also declares no repositories, and an operator reading the refusal
    should see both rather than fix one and meet the other.
    """

    state_dir: Path
    plan_dir: str | None
    run_id: str | None
    workspace_root: str | None
    registry_digest: str | None
    repositories: tuple[RepositoryDeclaration, ...]
    run_started_at: str | None
    run_finished_at: str | None
    paused: bool
    pause_reason: str | None
    paused_at: str | None
    contract_version: int | None
    ownership: Ownership
    lifecycle: Lifecycle
    record_observed: bool
    ineligible_reasons: tuple[Ineligibility, ...]
    #: The ``recoverable`` and ``user_action`` the run persisted in its own
    #: ``pause_policy`` block, or ``None`` when it published none. That block is
    #: the classification the runner paused under -- including what the pause
    #: reason alone cannot say, such as a spent verification repair budget -- and
    #: it is itself metadata, so reading it keeps this boundary metadata-only.
    pause_recoverable: bool | None = None
    pause_user_action: str | None = None

    @property
    def eligible(self) -> bool:
        """Whether there is enough identity here to ask AgentMux about this run.

        Never a grant. Authorization is a separate answer, rechecked before
        every context read, mutation and dispatch.
        """
        return not self.ineligible_reasons

    def paused_within(
        self,
        window_seconds: float = DEFAULT_PAUSE_WINDOW_SECONDS,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Whether this run paused inside the trailing ``window_seconds``.

        A pause this boundary cannot date is not in the window. Undated is not
        recent, and the window exists to keep the overseer off history nobody
        invoked it for -- so an unreadable timestamp excludes rather than
        includes. A pause stamped in the future is in the window: a clock skewed
        forward is a reason to look, not a reason to look away.
        """
        if self.lifecycle != "paused":
            return False
        paused_at = clock.parse_datetime(self.paused_at)
        if paused_at is None:
            return False
        moment = now if now is not None else clock.utc_now()
        return (moment - paused_at).total_seconds() <= window_seconds


@dataclass(frozen=True)
class Inventory:
    """Every run the corpus holds, plus what could not be seen.

    ``complete`` is false when any record could not be observed in full. It is
    the caller's signal that this is a partial view of the fleet -- not that any
    particular run ended.
    """

    state_root: Path
    candidates: tuple[Candidate, ...]
    warnings: tuple[str, ...]
    complete: bool

    def eligible(self) -> tuple[Candidate, ...]:
        """The candidates worth asking AgentMux about, in inventory order."""
        return tuple(candidate for candidate in self.candidates if candidate.eligible)
