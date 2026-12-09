"""Assurance closeout record: a human's verdict on what a run's audit was worth."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .assurance_models_primitives import (
    AssuranceError,
    _duplicates,
    _optional_text,
    _require_identifier,
    _require_issue_ids,
    _require_number,
    _require_object,
    _require_text,
    _require_timestamp,
    parse_issue_id,
)
from .assurance_models_vocab import (
    CLOSEOUT_OUTCOMES,
    MAX_ISSUE_REFERENCES,
    CloseoutOutcome,
)
from .literals import as_literal


@dataclass(frozen=True)
class Closeout:
    """A human's verdict on what a run's audit was worth."""

    run_id: str
    outcome: CloseoutOutcome
    recorded_at: str
    issue_ids: tuple[str, ...] = ()
    rework_minutes: float | None = None
    note: str | None = None
    plan_id: str | None = None
    replaces: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "issue_ids", tuple(parse_issue_id(item) for item in self.issue_ids)
        )
        duplicates = _duplicates(self.issue_ids)
        if duplicates:
            raise AssuranceError(
                f"closeout repeats issue id(s) {', '.join(duplicates)}"
            )
        if len(self.issue_ids) > MAX_ISSUE_REFERENCES:
            raise AssuranceError(
                f"closeout 'issue_ids' must hold at most {MAX_ISSUE_REFERENCES} "
                f"entries; got {len(self.issue_ids)}"
            )
        _require_identifier(self.run_id, label="closeout 'run_id'")
        as_literal(
            self.outcome, CLOSEOUT_OUTCOMES, "closeout 'outcome'", error=AssuranceError
        )
        _require_timestamp(self.recorded_at, label="closeout 'recorded_at'")
        if self.rework_minutes is not None:
            object.__setattr__(
                self,
                "rework_minutes",
                _require_number(
                    self.rework_minutes,
                    label="closeout 'rework_minutes'",
                    minimum=0.0,
                ),
            )
        if self.note is not None:
            _require_text(self.note, label="closeout 'note'")
        if self.plan_id is not None:
            _require_identifier(self.plan_id, label="closeout 'plan_id'")
        if self.replaces is not None:
            _require_identifier(self.replaces, label="closeout 'replaces'")

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "outcome": self.outcome,
            "recorded_at": self.recorded_at,
            "issue_ids": list(self.issue_ids),
            "rework_minutes": self.rework_minutes,
            "note": self.note,
            "plan_id": self.plan_id,
            "replaces": self.replaces,
        }


def parse_closeout(payload: object, *, label: str = "closeout") -> Closeout:
    """Parse one closeout record, failing closed."""
    data = _require_object(
        payload,
        label=label,
        allowed_keys=(
            "run_id",
            "outcome",
            "recorded_at",
            "issue_ids",
            "rework_minutes",
            "note",
            "plan_id",
            "replaces",
        ),
    )
    return Closeout(
        run_id=_require_identifier(data.get("run_id"), label=f"{label} 'run_id'"),
        outcome=as_literal(
            data.get("outcome"),
            CLOSEOUT_OUTCOMES,
            f"{label} 'outcome'",
            error=AssuranceError,
        ),
        recorded_at=_require_timestamp(
            data.get("recorded_at"), label=f"{label} 'recorded_at'"
        ),
        issue_ids=_require_issue_ids(
            data.get("issue_ids", []), label=f"{label} 'issue_ids'"
        ),
        rework_minutes=(
            None
            if data.get("rework_minutes") is None
            else _require_number(
                data.get("rework_minutes"),
                label=f"{label} 'rework_minutes'",
                minimum=0.0,
            )
        ),
        note=_optional_text(data.get("note"), label=f"{label} 'note'"),
        plan_id=(
            None
            if data.get("plan_id") is None
            else _require_identifier(data.get("plan_id"), label=f"{label} 'plan_id'")
        ),
        replaces=(
            None
            if data.get("replaces") is None
            else _require_identifier(data.get("replaces"), label=f"{label} 'replaces'")
        ),
    )
