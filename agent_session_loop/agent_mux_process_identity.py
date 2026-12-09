"""Process birth identity: a pid plus its start token, safe against pid reuse."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from typing import Any

from . import process_tree

MAX_START_TOKEN_CHARS = 128
MAX_PID = 4194304


@dataclass(frozen=True)
class ProcessIdentity:
    """A loop process a recycled pid cannot impersonate.

    A pid alone is not identity: the kernel hands it back out. The start token
    is the birth time ``ps`` reports for that pid, which is fixed for the life
    of the process, so the pair survives reuse. A pid whose birth cannot be
    read yields no identity at all rather than a half one.
    """

    pid: int
    start_token: str

    def to_dict(self) -> dict[str, Any]:
        return {"pid": self.pid, "start_token": self.start_token}


_BIRTH_LOCK = threading.Lock()
_BIRTH_CACHE: dict[int, str | None] = {}


def reset_process_identity_cache() -> None:
    """Forget every memoized birth token (tests only)."""
    with _BIRTH_LOCK:
        _BIRTH_CACHE.clear()


def process_identity(pid: int | None = None) -> ProcessIdentity | None:
    """Return this process's ``(pid, start token)`` pair, or ``None``.

    A process's birth time never changes, so the ``ps`` probe behind it runs
    once per pid and is memoized: the durable write path cannot afford a
    subprocess per state transition. ``None`` means the birth could not be
    established — no such process, an unparsable ``ps``, a spawn failure — and
    is reported as "no process" rather than as a pid with an empty token,
    because a pid a consumer cannot authenticate is worse than none.
    """
    resolved = os.getpid() if pid is None else pid
    if resolved <= 0 or resolved > MAX_PID:
        return None
    with _BIRTH_LOCK:
        cached = _BIRTH_CACHE.get(resolved, "")
    if cached == "":
        birth = process_tree.process_birth(resolved)
        with _BIRTH_LOCK:
            _BIRTH_CACHE[resolved] = birth
        cached = birth
    if not isinstance(cached, str) or not cached:
        return None
    return ProcessIdentity(pid=resolved, start_token=cached[:MAX_START_TOKEN_CHARS])
