"""Probe a harness CLI for its version and order dotted versions.

Runs ``<executable> --version`` without ever raising, memoizes the result per
executable identity, and parses and compares the dotted numeric versions the
compatibility policy is written in. The policy and classification live in
:mod:`agent_session_loop.harness_compatibility`.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import tempfile
from collections.abc import Mapping, Sequence

from .harness_compatibility_models import POLICY, Probe
from .harnesses import HarnessName

#: How long a version probe may take before it is abandoned. A harness CLI that
#: cannot print its own version in this window is reported as ``unknown``
#: rather than waited on: preflight runs this on the path to every run.
PROBE_TIMEOUT_SECONDS = 20.0

#: Environment switch that skips probing entirely. Set it to ``0`` on a host
#: where spawning the harness is undesirable; every harness then reports
#: ``unknown`` with reason ``probe-disabled``, which warns and never blocks.
PROBE_ENV_VAR = "ASL_HARNESS_VERSION_PROBE"

#: First dotted numeric run in the CLI's ``--version`` output. Every supported
#: harness embeds its version in a different sentence - ``codex-cli 0.149.1``,
#: ``2.1.231 (Claude Code)``, ``GitHub Copilot CLI 1.0.80.`` - so the shape is
#: matched rather than the surrounding prose.
_VERSION_PATTERN = re.compile(r"(?<![0-9.])([0-9]+(?:\.[0-9]+)+)(?![0-9])")


def parse_version(text: str) -> str | None:
    """Return the first dotted numeric version in ``text``, or ``None``."""
    match = _VERSION_PATTERN.search(text)
    return match.group(1) if match else None


def version_key(version: str) -> tuple[int, ...]:
    """Comparable form of a dotted numeric version.

    Non-numeric trailing segments are dropped rather than guessed at, so
    ``1.2.3-beta.1`` orders as ``1.2.3``. A prerelease that ASL must refuse
    belongs in :attr:`HarnessPolicy.blocked` by its exact string.
    """
    parts: list[int] = []
    for segment in version.split("."):
        if segment.isdigit():
            parts.append(int(segment))
            continue
        # A segment that is only partly numeric ends the comparable prefix:
        # `3-beta` contributes 3 and nothing after it is ordered, so
        # `1.2.3-beta.1` and `1.2.3` compare equal rather than the prerelease
        # sorting above its own release.
        leading = segment[: len(segment) - len(segment.lstrip("0123456789"))]
        if leading:
            parts.append(int(leading))
        break
    return tuple(parts)


def compare_versions(left: str, right: str) -> int:
    """Three-way compare two dotted versions, padding the shorter one."""
    left_key, right_key = version_key(left), version_key(right)
    width = max(len(left_key), len(right_key))
    padded_left = left_key + (0,) * (width - len(left_key))
    padded_right = right_key + (0,) * (width - len(right_key))
    if padded_left < padded_right:
        return -1
    return 1 if padded_left > padded_right else 0


def probing_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Whether version probing is switched on for this process."""
    source = os.environ if env is None else env
    raw = source.get(PROBE_ENV_VAR, "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


#: In-process probe memo keyed by the resolved executable's identity, so one
#: preflight (and one run that re-enters preflight) spawns each harness at most
#: once. Keyed by ``(path, size, mtime_ns)`` rather than by path alone: an
#: upgrade during a long-lived supervisor changes at least one of those.
_probe_cache: dict[tuple[str, int, int], Probe] = {}


def _executable_identity(path: str) -> tuple[str, int, int] | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (path, stat.st_size, stat.st_mtime_ns)


def probe_executable(
    harness: HarnessName,
    executable: str,
    *,
    timeout_seconds: float = PROBE_TIMEOUT_SECONDS,
    env: Mapping[str, str] | None = None,
    use_cache: bool = True,
) -> Probe:
    """Run ``<executable> --version`` and report what it said.

    This never fails: every way of learning nothing (probing switched off, a
    non-zero exit, a timeout, an unreadable executable, unparseable output)
    comes back as a :class:`Probe` with ``version`` unset and a ``reason``
    naming the outcome. Classification turns that into ``unknown``, which warns.
    """
    if not probing_enabled(env):
        return Probe(harness, executable, None, "", "probe-disabled")

    identity = _executable_identity(executable)
    if use_cache and identity is not None and identity in _probe_cache:
        return _probe_cache[identity]

    policy = POLICY[harness]
    argv = [executable, *policy.version_argv]
    try:
        returncode, output = _run_version_command(argv, timeout_seconds)
    except OSError as error:
        probe = Probe(harness, executable, None, str(error), "probe-error")
    else:
        if returncode is None:
            probe = Probe(harness, executable, None, output, "probe-timeout")
        elif returncode != 0:
            probe = Probe(
                harness,
                executable,
                None,
                output,
                f"probe-exit-{returncode}",
            )
        else:
            version = parse_version(output)
            probe = Probe(
                harness,
                executable,
                version,
                output,
                "probed" if version else "unparseable-version",
            )
    if use_cache and identity is not None:
        _probe_cache[identity] = probe
    return probe


def _run_version_command(
    argv: Sequence[str], timeout_seconds: float
) -> tuple[int | None, str]:
    """Run ``argv`` and return its exit status (``None`` on timeout) and output.

    Output goes to temporary files rather than pipes, and the wait is on the
    process itself: a CLI that leaves a background child holding its stdout
    has still answered once it exits. On a timeout the whole process group is
    killed and whatever it printed so far is kept.
    """
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )
        try:
            returncode: int | None = process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            returncode = None
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        texts = []
        for stream in (stdout, stderr):
            stream.seek(0)
            # A CLI may print bytes that are not UTF-8; quote them rather than
            # raising, because this probe must never fail.
            texts.append(stream.read().decode("utf-8", errors="replace"))
    return returncode, "\n".join(texts).strip()


def clear_probe_cache() -> None:
    """Forget every memoized probe. Test seam; also safe at runtime."""
    _probe_cache.clear()
