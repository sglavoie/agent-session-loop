"""Decide whether a lock's recorded owner can still be holding it."""

from __future__ import annotations

from typing import Any

from . import (
    process_sampling,
    process_tree,
    state,
)


def _owner_gone_reason(pid: int, raw: dict[str, Any]) -> str | None:
    """Say why this host's ``pid`` cannot be the lock's owner, or ``None``.

    A live pid alone is not the owner: after a SIGKILL or a reboot the pid can
    be reused by an unrelated process, which would hold the plan locked
    forever. A recorded ``process_start`` that differs from the live
    process's is that proof. An unknown start time proves nothing. A time-zone
    offset also proves nothing for a legacy lock written before ps was pinned
    to UTC; newer locks require an exact match.
    """
    if not state.is_pid_running(pid):
        return f"pid {pid} is not running"
    recorded = raw.get("process_start")
    if not isinstance(recorded, str) or not recorded:
        return None
    current = process_tree.process_birth(pid)
    # A start time recorded before births were pinned to UTC can differ from
    # the live one by its writer's time-zone offset alone; that proves nothing.
    if current is None:
        return None
    # New locks and their ps probes both use UTC. Legacy locks did not pin the
    # writer's zone, so they alone need offset tolerance.
    if raw.get("process_start_utc") is True:
        if recorded == current:
            return None
    elif process_sampling.birth_may_match(recorded, current):
        return None
    return f"pid {pid} was reused by a process started at {current}"
