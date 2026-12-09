"""Harness CLI version compatibility policy.

ASL launches three third-party command-line harnesses, and each of them ships
on its own release cadence. This module is the one place that says which
versions this build has actually been exercised against, and what happens when
the installed CLI is not one of them.

The policy has exactly three outcomes and they are deliberately asymmetric:

``supported``
    The installed version is inside the pinned window: the latest and the
    previous line this build was smoke-tested against, and everything between
    them.

``unknown``
    Everything else that is not positively known to be broken - a version
    newer than the pinned latest, an older one nobody has retested, an
    executable that would not report a version, or output this module cannot
    parse. It **warns**. Refusing to run on an unrecognised version would make
    every harness release an outage, and a version ASL has not tested is not
    evidence of incompatibility.

``incompatible``
    A version listed in :attr:`HarnessPolicy.blocked` or older than
    :attr:`HarnessPolicy.minimum`. It **blocks**, because a known-broken
    harness produces a run whose evidence cannot be trusted, and a run that
    cannot be trusted is worse than one that never started.

Probing is a no-model-use operation by construction: the only subprocess this
module ever runs is ``<executable> --version``, which prints a build string and
exits. Nothing here sends a prompt, opens a session, or reaches a provider, so
the scheduled compatibility smokes can run on every supported harness release
without incurring model usage.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import harness_local_evidence, harness_version_probe, harnesses, responses
from .harness_compatibility_models import (
    POLICY,
    Compatibility,
)
from .harness_version_probe import (
    PROBE_TIMEOUT_SECONDS,
    compare_versions,
)
from .harnesses import HARNESS_NAMES, HarnessName

#: Schema version of the :func:`report_payload` document. Consumers (the
#: scheduled CI smoke, `asl harness-compat --json`) branch on this.
SCHEMA_VERSION = 1


def classify(harness: HarnessName, version: str | None) -> Compatibility:
    """Classify one harness version against :data:`POLICY`."""
    policy = POLICY[harness]
    if version is None:
        return Compatibility(
            harness=harness,
            status="unknown",
            version=None,
            executable=None,
            reason="version-unavailable",
            detail=(
                f"{harness} did not report a parseable version; "
                f"tested versions are {' and '.join(policy.pinned_versions())}"
            ),
        )
    if version in policy.blocked:
        return Compatibility(
            harness=harness,
            status="incompatible",
            version=version,
            executable=None,
            reason="blocked-version",
            detail=(
                f"{harness} {version} is a known-incompatible release; "
                f"upgrade to {policy.latest}"
            ),
        )
    if compare_versions(version, policy.minimum) < 0:
        return Compatibility(
            harness=harness,
            status="incompatible",
            version=version,
            executable=None,
            reason="below-minimum",
            detail=(
                f"{harness} {version} is older than the minimum supported "
                f"{policy.minimum}; upgrade to {policy.latest}"
            ),
        )
    if (
        compare_versions(version, policy.previous) >= 0
        and compare_versions(version, policy.latest) <= 0
    ):
        return Compatibility(
            harness=harness,
            status="supported",
            version=version,
            executable=None,
            reason="pinned-window",
            detail=(
                f"{harness} {version} is inside the tested window "
                f"{policy.previous}..{policy.latest}"
            ),
        )
    if compare_versions(version, policy.latest) > 0:
        return Compatibility(
            harness=harness,
            status="unknown",
            version=version,
            executable=None,
            reason="newer-than-tested",
            detail=(
                f"{harness} {version} is newer than the tested "
                f"{policy.latest}; this pairing has not been smoke-tested"
            ),
        )
    return Compatibility(
        harness=harness,
        status="unknown",
        version=version,
        executable=None,
        reason="older-than-tested",
        detail=(
            f"{harness} {version} is older than the tested {policy.previous} "
            f"but at or above the minimum {policy.minimum}"
        ),
    )


def check_executable(
    harness: HarnessName,
    executable: str,
    *,
    timeout_seconds: float = PROBE_TIMEOUT_SECONDS,
    use_cache: bool = True,
) -> Compatibility:
    """Probe ``executable`` and classify what it reported."""
    probe = harness_version_probe.probe_executable(
        harness,
        executable,
        timeout_seconds=timeout_seconds,
        use_cache=use_cache,
    )
    classified = classify(harness, probe.version)
    reason = classified.reason if probe.version else probe.reason
    detail = classified.detail
    if probe.version is None and probe.raw_output:
        detail = f"{detail} (output: {_summarize(probe.raw_output)})"
    return Compatibility(
        harness=classified.harness,
        status=classified.status,
        version=classified.version,
        executable=executable,
        reason=reason,
        detail=detail,
    )


def _summarize(text: str, limit: int = 160) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1] + "…"


def check_harness(
    harness: HarnessName,
    *,
    resolver: Callable[[str], str | None] | None = None,
    timeout_seconds: float = PROBE_TIMEOUT_SECONDS,
    use_cache: bool = True,
) -> Compatibility:
    """Resolve ``harness`` on PATH, probe it, and classify the result.

    An unresolvable executable is ``unknown``, not ``incompatible``: preflight
    already refuses a missing harness with its own red finding, and this module
    must not turn "not installed" into "known broken".
    """
    resolve = resolver if resolver is not None else _default_resolver
    executable = resolve(harness)
    if executable is None:
        return Compatibility(
            harness=harness,
            status="unknown",
            version=None,
            executable=None,
            reason="executable-not-found",
            detail=f"{harness} was not found on PATH",
        )
    return check_executable(
        harness,
        executable,
        timeout_seconds=timeout_seconds,
        use_cache=use_cache,
    )


def _default_resolver(harness: str) -> str | None:
    try:
        adapter = harnesses.get_adapter(harness)
    except harnesses.HarnessError:
        return None
    return adapter.resolve_executable()


def check_all(
    harnesses_to_check: Sequence[HarnessName] | None = None,
    *,
    resolver: Callable[[str], str | None] | None = None,
    timeout_seconds: float = PROBE_TIMEOUT_SECONDS,
    use_cache: bool = True,
) -> tuple[Compatibility, ...]:
    """Classify every requested harness once, in :data:`HARNESS_NAMES` order."""
    wanted = set(harnesses_to_check or HARNESS_NAMES)
    requested = tuple(name for name in HARNESS_NAMES if name in wanted)
    return tuple(
        check_harness(
            harness,
            resolver=resolver,
            timeout_seconds=timeout_seconds,
            use_cache=use_cache,
        )
        for harness in requested
    )


def report_payload(
    results: Sequence[Compatibility], *, strict: bool = False
) -> dict[str, Any]:
    """The stable JSON document for ``asl harness-compat --json``.

    ``ok`` agrees with :func:`exit_code`: under ``strict`` an unknown harness
    fails the check, so it is not ``ok`` either.
    """
    counts = {"supported": 0, "unknown": 0, "incompatible": 0}
    for result in results:
        counts[result.status] += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "command": "harness-compat",
        "ok": exit_code(results, strict=strict) == 0,
        "model_use": False,
        "counts": counts,
        "harnesses": [result.payload() for result in results],
    }


def exit_code(results: Sequence[Compatibility], *, strict: bool) -> int:
    """0 clean, 1 when anything blocks, 3 when ``--strict`` rejects a warning."""
    if any(result.blocks for result in results):
        return 1
    if strict and any(result.status != "supported" for result in results):
        return 3
    return 0


def _format_text(
    results: Sequence[Compatibility],
    evidence: Mapping[str, dict[str, Any] | None] | None = None,
) -> str:
    marks = {"supported": "ok", "unknown": "warn", "incompatible": "BLOCK"}
    lines = []
    for result in results:
        version = result.version or "unknown"
        found = (evidence or {}).get(result.harness)
        local = harness_local_evidence.describe(found)
        mark = marks[result.status]
        if result.status == "unknown" and harness_local_evidence.proven(found):
            # Outside the smoke-tested window but proven by this machine's own
            # runs: not a warning. `--strict` and the JSON status still follow
            # the pinned window, which is what a release gate asks about.
            mark = "ok"
        elif result.status == "unknown" and not harness_local_evidence.in_use(found):
            # Installed but never launched here: say so plainly instead of
            # warning. The day it is used, the first preflight reports its
            # version, and this row warns until turns have completed on it.
            mark = "idle"
        lines.append(
            f"{mark:>5}  {result.harness:<8} {version:<12} "
            f"{result.reason}: {result.detail}{local}"
        )
    return "\n".join(lines)


def _local_evidence(
    results: Sequence[Compatibility], state_dir: str | None
) -> dict[str, dict[str, Any] | None]:
    """Local run evidence for each version the pinned window cannot vouch for."""
    return {
        result.harness: harness_local_evidence.completed_turns(
            result.harness, result.version, state_dir=state_dir
        )
        for result in results
        if result.status == "unknown" and result.version
    }


def harness_compat_from_args(args: argparse.Namespace) -> int:
    """``asl harness-compat`` entry point."""
    requested: tuple[HarnessName, ...] = tuple(getattr(args, "harness", None) or ())
    results = check_all(requested or None)
    strict = bool(getattr(args, "strict", False))
    evidence = _local_evidence(results, getattr(args, "state_dir", None))
    if getattr(args, "json", False):
        payload = report_payload(results, strict=strict)
        for row in payload["harnesses"]:
            row["local_evidence"] = evidence.get(row["harness"])
        responses.print_json(payload)
    else:
        print(_format_text(results, evidence))
    return exit_code(results, strict=strict)
