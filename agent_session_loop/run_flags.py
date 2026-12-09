"""Declarative single source of truth for the ``asl run`` flag surface.

Historically the ``asl run`` option surface was defined twice: once in
``cli.py``'s run subparser (real user-facing defaults) and again, hand-mirrored,
in ``skills/asl/scripts/asl_autopilot.py``'s ``_build_run_parser`` (the
supervisor helper, which needs ``None`` defaults so it can tell which flags the
operator actually passed). The two drifted whenever a flag changed.

This module replaces both hand-written parsers with one declarative spec
(:data:`~agent_session_loop.run_flag_spec.RUN_FLAG_SPEC`).
:func:`add_run_arguments` builds an ``argparse`` parser from the spec in one of
three modes, and :func:`validate_run_namespace` holds the numeric/harness
cross-field checks that both ``run_inputs._validate_run_inputs`` and the
supervisor helper enforce, so they can never disagree.

The spec emits flags in the same fixed order the helper's argv reconstruction
uses (``asl_autopilot.parse_command``), so a reconstructed child ``argv`` stays
canonical without any extra bookkeeping.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from typing import Any

from .cli_parser_support import POSITIVE_INTEGER, flag_refusal
from .run_flag_spec import RUN_FLAG_SPEC, RunFlag


@dataclass(frozen=True)
class FlagError:
    """A single validation failure carrying its stable operator-facing message."""

    message: str


_MODES = ("cli", "supervisor", "resume")


def _supervisor_default(cli_default: Any) -> Any:
    """Strip a meaningful CLI default so the helper can detect user intent.

    Value/tri-state flags collapse to ``None`` (``--cwd``, ``--harness``,
    ``--unsafe-bypass``); boolean ``store_true`` flags whose CLI default is
    already ``False`` keep it, matching the helper's historical parser.
    """
    if cli_default is None or cli_default is False:
        return cli_default
    return None


def _default_for(flag: RunFlag, mode: str) -> Any:
    if mode == "resume":
        return argparse.SUPPRESS
    if mode == "supervisor" and flag.dest == "spark":
        # The paired opt-in/opt-out flags default to False in the real CLI, but
        # the supervisor needs a tri-state so it emits neither flag unless the
        # operator supplied one.
        return None
    if mode == "supervisor":
        return _supervisor_default(flag.cli_default)
    return flag.cli_default


def _add_flag(container: Any, flag: RunFlag, mode: str) -> None:
    if flag.positional:
        # Positionals are always required; a default is meaningless and the
        # help is only rendered for the CLI parser (the supervisor parser is
        # built with add_help=False).
        container.add_argument(flag.dest, metavar=flag.metavar, help=flag.help or None)
        return

    kwargs: dict[str, Any] = {
        "dest": flag.dest,
        "default": _default_for(flag, mode),
    }
    if flag.action is not None:
        kwargs["action"] = flag.action
    if flag.action == "store_const":
        kwargs["const"] = flag.const
    if flag.type is not None:
        kwargs["type"] = flag.type
    if flag.choices is not None:
        kwargs["choices"] = flag.choices
    if flag.metavar is not None:
        kwargs["metavar"] = flag.metavar
    if flag.help:
        kwargs["help"] = flag.help
    container.add_argument(*flag.option_strings, **kwargs)


def add_run_arguments(
    parser: argparse.ArgumentParser, mode: str = "cli"
) -> argparse.ArgumentParser:
    """Populate ``parser`` with the ``asl run`` flag surface from the spec.

    ``mode`` selects the default policy: ``"cli"`` uses the real user-facing
    defaults, ``"supervisor"`` uses ``None`` defaults so the helper can detect
    operator-supplied flags, and ``"resume"`` suppresses unset flags entirely so
    they can be overlaid onto a persisted run config.
    """
    if mode not in _MODES:
        raise ValueError(f"unknown mode {mode!r}; expected one of {_MODES}")

    groups: dict[str, Any] = {}
    for flag in RUN_FLAG_SPEC:
        if flag.mutex_group is None:
            container: Any = parser
        else:
            container = groups.get(flag.mutex_group)
            if container is None:
                container = parser.add_mutually_exclusive_group()
                groups[flag.mutex_group] = container
        _add_flag(container, flag, mode)
    return parser


def validate_run_namespace(
    ns: argparse.Namespace,
    *,
    defer_resume_dependent: bool = False,
    default_max_review_fix_cycles: int | None = None,
    default_max_review_fix_cycles_ceiling: int | None = None,
) -> list[FlagError]:
    """Return the shared numeric/harness cross-field errors for ``ns``.

    This is the single source of truth for the checks that both
    ``run_inputs._validate_run_inputs`` and the supervisor helper enforce, so they
    can never disagree. Attributes are read defensively with ``getattr`` so a
    partial namespace (e.g. a resume overlay) validates cleanly. Callers decide
    how to surface the errors (the runner raises ``RunError`` from the first;
    the helper returns an ``invalid-argument`` parse failure).

    ``defer_resume_dependent`` skips the cross-field checks whose verdict depends
    on values a ``--resume`` overlay may still restore from the persisted
    ``run_config`` — specifically ``--review-harness-model`` requiring
    ``--review-harness``, where the harness can be rehydrated from state. The
    runner validates *after* applying the resume overlay (``_apply_resume_config``
    runs before ``run_inputs._validate_run_inputs``), so it always sees the
    effective config and never sets this flag. The supervisor helper validates
    the raw command *before* any overlay, so it sets this flag on a resume
    command and safely defers the check to the child, which the runner re-runs
    against the overlaid namespace. This keeps supervisor and runner parity for
    a model-only resume override while still rejecting the same misuse on a
    non-resume command. The same deferral applies to checking the default
    ``--max-review-fix-cycles`` against the ceiling: a resume restores the
    persisted cap, so only the overlaid namespace knows the effective value.
    """
    errors: list[FlagError] = []

    timeout = getattr(ns, "timeout", None)
    if timeout is not None and timeout <= 0:
        errors.append(FlagError(flag_refusal("--timeout", POSITIVE_INTEGER, timeout)))

    max_sessions = getattr(ns, "max_sessions", None)
    if max_sessions is not None and max_sessions <= 0:
        errors.append(
            FlagError(flag_refusal("--max-sessions", POSITIVE_INTEGER, max_sessions))
        )

    max_pending = getattr(ns, "max_pending_sessions", None)
    if max_pending is not None and max_pending <= 0:
        errors.append(
            FlagError(
                flag_refusal("--max-pending-sessions", POSITIVE_INTEGER, max_pending)
            )
        )

    max_repair_group_attempts = getattr(ns, "max_repair_group_attempts", None)
    if max_repair_group_attempts is not None and max_repair_group_attempts < 0:
        errors.append(
            FlagError("--max-repair-group-attempts must be zero or a positive integer")
        )

    cycles = getattr(ns, "max_review_fix_cycles", None)
    if cycles is not None and cycles < 0:
        errors.append(
            FlagError("--max-review-fix-cycles must be zero or a positive integer")
        )

    legacy_cycles = getattr(ns, "max_review_fix_plans", None)
    if legacy_cycles is not None and legacy_cycles < 0:
        errors.append(
            FlagError("--max-review-fix-plans must be zero or a positive integer")
        )

    if cycles is not None and legacy_cycles is not None:
        errors.append(
            FlagError(
                "--max-review-fix-plans is a deprecated alias of "
                "--max-review-fix-cycles; pass only one"
            )
        )

    cycle_ceiling = getattr(ns, "max_review_fix_cycles_ceiling", None)
    if cycle_ceiling is not None and cycle_ceiling < 0:
        errors.append(
            FlagError(
                "--max-review-fix-cycles-ceiling must be zero or a positive integer"
            )
        )
    if cycle_ceiling is None:
        cycle_ceiling = default_max_review_fix_cycles_ceiling
    effective_cycles = cycles if cycles is not None else legacy_cycles
    # A fresh run whose cap is left at its default is still bound by the
    # ceiling, or ``--resume`` would restore that default and refuse a run the
    # first launch accepted.
    if effective_cycles is None and not defer_resume_dependent:
        effective_cycles = default_max_review_fix_cycles
    if (
        effective_cycles is not None
        and cycle_ceiling is not None
        and effective_cycles > cycle_ceiling
    ):
        errors.append(
            FlagError(
                "--max-review-fix-cycles "
                f"{effective_cycles} exceeds "
                f"--max-review-fix-cycles-ceiling {cycle_ceiling}"
            )
        )

    harness = getattr(ns, "harness", None)
    if getattr(ns, "spark", False) and harness not in (None, "codex"):
        errors.append(FlagError("--spark requires the initial --harness to be 'codex'"))
    review_harness = getattr(ns, "review_harness", None)
    if review_harness is not None and review_harness == harness:
        errors.append(
            FlagError(
                f"--review-harness must differ from --harness (both set to {harness!r})"
            )
        )

    review_harness_model = getattr(ns, "review_harness_model", None)
    if (
        review_harness_model is not None
        and review_harness is None
        and not defer_resume_dependent
    ):
        errors.append(FlagError("--review-harness-model requires --review-harness"))

    audit_timeout = getattr(ns, "audit_timeout", None)
    if audit_timeout is not None and audit_timeout <= 0:
        errors.append(
            FlagError(flag_refusal("--audit-timeout", POSITIVE_INTEGER, audit_timeout))
        )

    # An audit harness that equals the implementation harness would grade its
    # own turns. It may equal the review harness, which was already independent
    # of the implementation, and --audit-harness-model deliberately carries no
    # --audit-harness requirement: it also overrides the model an inherited
    # review role would have supplied.
    audit_harness = getattr(ns, "audit_harness", None)
    if audit_harness is not None and audit_harness == harness:
        errors.append(
            FlagError(
                f"--audit-harness must differ from --harness (both set to {harness!r})"
            )
        )

    return errors
