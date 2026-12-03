"""The operator's accept/dismiss record for ``asl retro`` patterns.

Patterns are recomputed from the corpus on every scan; only the operator's
judgement about them is stored, in ``<state root>/retro/decisions.json``:

- ``accepted``: the pattern is a real hazard. ``asl retro check`` reports it as
  a warning a plan must address (or knowingly accept) before launch.
- ``dismissed``: noise, or a cost the operator chose to pay. It no longer
  appears in ``asl retro`` or ``asl retro check`` output unless ``--all``.

A pattern without a decision is a candidate: still reported, as advice. The
file is small JSON written atomically; a symlink or non-regular file in its
place is refused rather than followed."""

from __future__ import annotations

import json
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import durability, state

DECISIONS_DIR_NAME = "retro"
DECISIONS_FILE_NAME = "decisions.json"
DECISIONS_SCHEMA_VERSION = 1

DECISION_ACCEPTED = "accepted"
DECISION_DISMISSED = "dismissed"
DECISIONS = (DECISION_ACCEPTED, DECISION_DISMISSED)


class DecisionsError(ValueError):
    """The decisions file cannot be read or written safely."""


@dataclass(frozen=True)
class Decision:
    """One operator verdict on one pattern id."""

    pattern_id: str
    decision: str
    note: str | None
    decided_at: str
    title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-ready record."""
        return {
            "pattern_id": self.pattern_id,
            "decision": self.decision,
            "note": self.note,
            "decided_at": self.decided_at,
            "title": self.title,
        }


def decisions_path(state_dir: str | Path | None = None) -> Path:
    """Return the decisions file under the selected state root."""
    return state.state_root(state_dir) / DECISIONS_DIR_NAME / DECISIONS_FILE_NAME


def _refuse_special(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError as error:
        raise DecisionsError(f"could not inspect {path}: {error}") from error
    if not stat.S_ISREG(info.st_mode):
        raise DecisionsError(f"refusing {path}: not a regular file")


def load_decisions(state_dir: str | Path | None = None) -> dict[str, Decision]:
    """Return every recorded decision keyed by pattern id (empty when none)."""
    path = decisions_path(state_dir)
    _refuse_special(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as error:
        raise DecisionsError(f"could not read {path}: {error}") from error
    try:
        payload = json.loads(raw)
    except ValueError as error:
        raise DecisionsError(f"{path} is not valid JSON: {error}") from error
    entries = payload.get("decisions") if isinstance(payload, dict) else None
    if not isinstance(entries, dict):
        raise DecisionsError(f"{path} has no `decisions` object")
    decisions: dict[str, Decision] = {}
    for pattern_id, entry in entries.items():
        if not isinstance(entry, dict) or entry.get("decision") not in DECISIONS:
            continue
        note = entry.get("note")
        title = entry.get("title")
        decisions[pattern_id] = Decision(
            pattern_id=pattern_id,
            decision=entry["decision"],
            note=note if isinstance(note, str) else None,
            decided_at=str(entry.get("decided_at") or ""),
            title=title if isinstance(title, str) else None,
        )
    return decisions


def record_decision(
    pattern_id: str,
    decision: str | None,
    *,
    note: str | None = None,
    title: str | None = None,
    state_dir: str | Path | None = None,
    now: datetime | None = None,
) -> Decision | None:
    """Record (or with ``decision=None`` clear) the verdict for one pattern."""
    if decision is not None and decision not in DECISIONS:
        raise DecisionsError(f"unknown decision {decision!r}")
    path = decisions_path(state_dir)
    decisions = load_decisions(state_dir)
    recorded: Decision | None = None
    if decision is None:
        decisions.pop(pattern_id, None)
    else:
        recorded = Decision(
            pattern_id=pattern_id,
            decision=decision,
            note=note,
            decided_at=(now or datetime.now(UTC)).isoformat(),
            title=title,
        )
        decisions[pattern_id] = recorded
    payload = {
        "schema_version": DECISIONS_SCHEMA_VERSION,
        "decisions": {
            key: {k: v for k, v in value.to_dict().items() if k != "pattern_id"}
            for key, value in sorted(decisions.items())
        },
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise DecisionsError(f"could not create {path.parent}: {error}") from error
    if path.parent.is_symlink() or not path.parent.is_dir():
        raise DecisionsError(f"refusing {path.parent}: not a real directory")
    _refuse_special(path)
    try:
        durability.replace_bytes(
            path,
            (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
    except OSError as error:
        raise DecisionsError(f"could not write {path}: {error}") from error
    return recorded
