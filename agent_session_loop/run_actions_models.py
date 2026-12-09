"""Shared action vocabulary: refusal, outcome and guard types."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from . import action_rules as portable_actions
from . import (
    intervention,
    plan_launch,
)
from . import operation_rules as operations

#: The ASL intervention action each shared action validates as. ``launch`` has
#: no row: there is no run to be fresh about before one exists, and what stands
#: in front of a launch is the caller's own conflict guard.
_ASL_ACTION: Mapping[str, str] = {
    portable_actions.ACTION_RESUME: intervention.ACTION_RESUME,
    portable_actions.ACTION_REPLY: intervention.ACTION_REPLY,
}


class ActionRefused(Exception):
    """A caller's own guard refused this action before anything was attempted.

    Carried as an exception rather than a return value so the journal row is
    closed out on the way past: a refusal that leaves an admitted operation
    open would hold the plan's scope against a mutation that never ran.
    """

    def __init__(self, reason: str, message: str, *, status: int = 409) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.status = status


@dataclass(frozen=True)
class ActionOutcome:
    """What one shared action did, in identifiers rather than in content."""

    action: str
    method: str
    operation: dict[str, Any]
    facts: intervention.RunFacts
    replayed: bool = False
    launch: plan_launch.LaunchResult | None = None
    closure_id: str | None = None
    question_id: str | None = None
    #: The admission this action was let through by, kept so a surface can
    #: answer a replay in whatever shape its clients already expect.
    admission: operations.Admission | None = None

    @property
    def operation_id(self) -> str:
        return str(self.operation.get("operation_id", ""))

    @property
    def status(self) -> str:
        return str(self.operation.get("status", ""))


Guard = Callable[[intervention.RunFacts], tuple[str, str] | None]
