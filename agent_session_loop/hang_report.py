"""What a suspected worker hang means, for the surfaces that tell a person.

The runner decides that a turn looks hung and records the evidence on the
active turn. This module only reads that record: it words the suspicion, and
decides when it is firm enough to interrupt a supervising agent.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from .turn_execution_constants import HANG_REASON_RESULT_RECEIVED, HANG_REASON_ZERO_CPU

#: A reply that ended with a process still alive is reported once it has stood
#: this long, which leaves the runner time for its own recovery attempt.
RESULT_RECEIVED_REPORT_SECONDS = 60.0
#: Silence without that evidence is reported much later: a quiet turn is usually
#: waiting on a long command.
IDLE_REPORT_SECONDS = 900.0
#: A hang that is still there is reported again this often, so one missed report
#: cannot leave a stuck worker unnoticed.
REPEAT_REPORT_SECONDS = 1800.0


def hang_cause(reason: Any) -> str:
    """Say what the evidence behind one suspicion is."""
    if reason == HANG_REASON_RESULT_RECEIVED:
        return "its reply ended but a process it started is still running"
    if reason == HANG_REASON_ZERO_CPU:
        return "it has printed nothing and used no CPU"
    return "it has printed nothing"


def reportable_hang(
    active_turn: Mapping[str, Any] | None, *, now: datetime
) -> dict[str, Any] | None:
    """Return the hang worth reporting for this turn, or ``None``.

    ``episode`` identifies the suspicion, so a caller can tell a new hang from
    one it already reported.
    """
    # A turn waiting for a reply is quiet on purpose; its question is reported.
    if not isinstance(active_turn, Mapping) or active_turn.get("input_wait_active"):
        return None
    block = active_turn.get("hang_suspected")
    block = block if isinstance(block, Mapping) else {}
    reason = block.get("reason")
    detected_at = _parse(block.get("detected_at"))
    idle = active_turn.get("idle_seconds")
    idle = float(idle) if isinstance(idle, (int, float)) else 0.0
    cpu = active_turn.get("hang_cpu_progress")
    progressing = isinstance(cpu, Mapping) and cpu.get("progressing") is True
    result_stuck = (
        reason == HANG_REASON_RESULT_RECEIVED
        and detected_at is not None
        and (now - detected_at).total_seconds() >= RESULT_RECEIVED_REPORT_SECONDS
    )
    if not result_stuck and (idle < IDLE_REPORT_SECONDS or progressing):
        return None
    session_id = active_turn.get("session_id")
    turn_index = active_turn.get("turn_index")
    since = block.get("detected_at") or active_turn.get("last_activity_at")
    return {
        "episode": f"{active_turn.get('run_id')}:{session_id}:{turn_index}:{since}",
        "run_id": active_turn.get("run_id"),
        "session_id": session_id,
        "turn_index": turn_index,
        "reason": reason,
        "since": since,
        "idle_seconds": idle,
    }


def _parse(stamp: Any) -> datetime | None:
    if not isinstance(stamp, str):
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
