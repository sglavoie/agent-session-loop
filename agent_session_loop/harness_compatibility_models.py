"""Types and the pinned support window for harness compatibility.

``Status`` and ``Severity`` are the classification vocabulary,
:class:`HarnessPolicy` and ``POLICY`` pin the supported window per harness, and
:class:`Probe` and :class:`Compatibility` carry what a version probe learned and
how it classified. Probing lives in :mod:`agent_session_loop.harness_version_probe`
and classification in :mod:`agent_session_loop.harness_compatibility`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from .harnesses import HarnessName

#: Outcome vocabulary. ``unknown`` warns; ``incompatible`` blocks.
Status = Literal["supported", "unknown", "incompatible"]

#: What a status does to a run. Kept separate from the status name so callers
#: branch on the consequence rather than on a string they have to interpret.
Severity = Literal["ok", "warn", "block"]

STATUS_SEVERITY: Mapping[Status, Severity] = {
    "supported": "ok",
    "unknown": "warn",
    "incompatible": "block",
}


@dataclass(frozen=True)
class HarnessPolicy:
    """The pinned support window for one harness CLI.

    ``latest`` and ``previous`` are the two lines the scheduled compatibility
    smoke installs and exercises. ``minimum`` is the oldest version this build
    will run at all; anything below it blocks. ``blocked`` names individual
    releases that are inside the window but known broken.
    """

    harness: HarnessName
    version_argv: tuple[str, ...]
    latest: str
    previous: str
    minimum: str
    blocked: tuple[str, ...] = ()
    note: str = ""

    def pinned_versions(self) -> tuple[str, ...]:
        """The versions the scheduled smoke is expected to cover."""
        if self.latest == self.previous:
            return (self.latest,)
        return (self.latest, self.previous)


#: The pinned window per harness, recorded against the versions this program
#: was developed and gated on. Moving any value here is a compatibility policy
#: change and belongs in the same commit as the smoke evidence that justifies
#: it.
POLICY: Mapping[HarnessName, HarnessPolicy] = {
    "codex": HarnessPolicy(
        harness="codex",
        version_argv=("--version",),
        latest="0.154.0",
        previous="0.148.0",
        minimum="0.140.0",
        note="Codex CLI reports `codex-cli <version>`.",
    ),
    "claude": HarnessPolicy(
        harness="claude",
        version_argv=("--version",),
        latest="2.1.236",
        previous="2.0.0",
        minimum="1.0.0",
        note="Claude Code reports `<version> (Claude Code)`.",
    ),
    "copilot": HarnessPolicy(
        harness="copilot",
        version_argv=("--version",),
        latest="1.0.80",
        previous="1.0.79",
        minimum="1.0.0",
        note="GitHub Copilot CLI reports `GitHub Copilot CLI <version>`.",
    ),
}


@dataclass(frozen=True)
class Probe:
    """What ``<executable> --version`` reported, or why nothing was learned."""

    harness: HarnessName
    executable: str | None
    version: str | None
    raw_output: str
    reason: str


@dataclass(frozen=True)
class Compatibility:
    """One harness classified against :data:`POLICY`."""

    harness: HarnessName
    status: Status
    version: str | None
    executable: str | None
    reason: str
    detail: str

    @property
    def severity(self) -> Severity:
        return STATUS_SEVERITY[self.status]

    @property
    def blocks(self) -> bool:
        return self.severity == "block"

    def payload(self) -> dict[str, Any]:
        policy = POLICY[self.harness]
        return {
            "harness": self.harness,
            "status": self.status,
            "severity": self.severity,
            "version": self.version,
            "executable": self.executable,
            "reason": self.reason,
            "detail": self.detail,
            "policy": {
                "latest": policy.latest,
                "previous": policy.previous,
                "minimum": policy.minimum,
                "blocked": list(policy.blocked),
            },
        }
