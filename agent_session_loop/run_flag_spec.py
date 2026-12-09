"""The declarative ``asl run`` flag table: :class:`RunFlag` and :data:`RUN_FLAG_SPEC`.

:mod:`agent_session_loop.run_flags` builds parsers from this table and validates
the resulting namespaces; this module holds only the data.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import harnesses


@dataclass(frozen=True)
class RunFlag:
    """Descriptor for one ``asl run`` option (or the ``plan_dir`` positional).

    One :class:`RunFlag` maps to exactly one ``argparse`` action, so options that
    share a destination (``--unsafe-bypass``/``--no-unsafe-bypass``,
    ``--commit-per-session``/``--commit-at-end``) get one descriptor each.
    """

    dest: str
    option_strings: tuple[str, ...] = ()
    positional: bool = False
    action: str | None = None
    type: Any = None
    choices: Any = None
    const: Any = None
    cli_default: Any = None
    help: str = ""
    mutex_group: str | None = None
    metavar: str | None = None


# The declarative flag surface, in the fixed order the CLI subparser and the
# helper's argv reconstruction both use. ``cli_default`` is the real user-facing
# default; the supervisor mode strips any meaningful default to ``None`` so the
# helper can detect operator-supplied flags, and the resume mode suppresses
# unset flags entirely (Session 4 overlays them onto a persisted config).
RUN_FLAG_SPEC: tuple[RunFlag, ...] = (
    RunFlag(
        dest="plan_dir",
        positional=True,
        metavar="PLAN_DIR",
        help="Split plan directory to execute",
    ),
    RunFlag(
        dest="cwd",
        option_strings=("--cwd",),
        help=(
            "Repository root for a legacy plan or workspace root for a "
            "registered plan (default: prepared root, or current directory "
            "for an unbound plan)"
        ),
    ),
    RunFlag(
        dest="harness",
        option_strings=("--harness",),
        choices=harnesses.HARNESS_NAMES,
        cli_default="codex",
        help="Agent harness to invoke (default: codex)",
    ),
    RunFlag(
        dest="review_harness",
        option_strings=("--review-harness",),
        choices=harnesses.HARNESS_NAMES,
        help=(
            "Append a generated final-review session to the plan and run it "
            "with this harness after all implementation sessions complete; "
            "must differ from --harness"
        ),
    ),
    RunFlag(
        dest="harness_model",
        option_strings=("--harness-model",),
        metavar="MODEL",
        help="Implementation baseline/fallback harness model to request",
    ),
    RunFlag(
        dest="spark",
        option_strings=("--spark",),
        action="store_true",
        cli_default=False,
        mutex_group="spark",
        help=(
            "Route eligible prepared Codex implementation sessions through "
            "gpt-5.3-codex-spark with automatic baseline fallback"
        ),
    ),
    RunFlag(
        dest="spark",
        option_strings=("--no-spark",),
        action="store_false",
        cli_default=False,
        mutex_group="spark",
        help="Disable Spark routing, including when overriding --resume state",
    ),
    RunFlag(
        dest="review_harness_model",
        option_strings=("--review-harness-model",),
        metavar="MODEL",
        help="Generated review harness model to request",
    ),
    RunFlag(
        dest="effort",
        option_strings=("--effort",),
        help="Harness reasoning effort to request",
    ),
    RunFlag(
        dest="timeout",
        option_strings=("--timeout",),
        metavar="SECONDS",
        type=int,
        help="Per-session harness timeout in seconds",
    ),
    RunFlag(
        dest="audit_harness",
        option_strings=("--audit-harness",),
        choices=harnesses.HARNESS_NAMES,
        help=(
            "Harness the supervisor audit runs as; must differ from --harness "
            "and may equal --review-harness. Defaults to the effective review "
            "harness when omitted"
        ),
    ),
    RunFlag(
        dest="audit_harness_model",
        option_strings=("--audit-harness-model",),
        metavar="MODEL",
        help=(
            "Supervisor audit model to request; wins over a model inherited "
            "from the review role and over the audit harness native default"
        ),
    ),
    RunFlag(
        dest="audit_effort",
        option_strings=("--audit-effort",),
        help=(
            "Supervisor audit reasoning effort; independent of --effort and "
            "left at the harness native default when omitted"
        ),
    ),
    RunFlag(
        dest="audit_timeout",
        option_strings=("--audit-timeout",),
        metavar="SECONDS",
        type=int,
        cli_default=600,
        help=(
            "Supervisor audit timeout in seconds, applied independently to "
            "each of at most two agent attempts (default: 600)"
        ),
    ),
    RunFlag(
        dest="supervisor_audit",
        option_strings=("--supervisor-audit",),
        action="store_true",
        cli_default=True,
        mutex_group="supervisor_audit",
        help="Audit ASL's own supervision after the loop finishes (default)",
    ),
    RunFlag(
        dest="supervisor_audit",
        option_strings=("--no-supervisor-audit",),
        action="store_false",
        cli_default=True,
        mutex_group="supervisor_audit",
        help=(
            "Skip the supervisor audit; the skip is recorded and no assurance "
            "issue is created"
        ),
    ),
    RunFlag(
        dest="max_sessions",
        option_strings=("--max-sessions",),
        type=int,
        help="Maximum sessions to complete before stopping",
    ),
    RunFlag(
        dest="max_pending_sessions",
        option_strings=("--max-pending-sessions",),
        type=int,
        help=(
            "Override the preflight pending-session budget gate "
            "(default: 24, which turns yellow at 25 pending sessions)"
        ),
    ),
    RunFlag(
        dest="max_repair_group_attempts",
        option_strings=("--max-repair-group-attempts",),
        type=int,
        cli_default=None,
        help=(
            "Maximum attempts for one repair_group before the runner stops "
            "reopening it (default: 2)"
        ),
    ),
    RunFlag(
        dest="max_review_fix_cycles",
        option_strings=("--max-review-fix-cycles",),
        type=int,
        help=(
            "Maximum automatic repair/rereview cycles after a findings "
            "review (default: 4). 0 still runs the review but creates no "
            "repair sessions"
        ),
    ),
    RunFlag(
        dest="max_review_fix_cycles_ceiling",
        option_strings=("--max-review-fix-cycles-ceiling",),
        type=int,
        cli_default=None,
        help=(
            "Absolute ceiling for --max-review-fix-cycles; values above it "
            "are rejected unless the ceiling is raised too (default: 8)"
        ),
    ),
    RunFlag(
        dest="max_review_fix_plans",
        option_strings=("--max-review-fix-plans",),
        type=int,
        help="Deprecated compatibility alias for --max-review-fix-cycles",
    ),
    RunFlag(
        dest="review_guard_exclude",
        option_strings=("--review-guard-exclude",),
        action="append",
        help=(
            "Repo-relative path the review mutation guard ignores; repeat for "
            "several paths. Merged with the os.pathsep-separated "
            "ASL_REVIEW_GUARD_EXCLUDE environment variable"
        ),
    ),
    RunFlag(
        dest="review_guard_include_ignored",
        option_strings=("--review-guard-include-ignored",),
        action="store_true",
        help=(
            "Include gitignored untracked files in the review mutation guard's "
            "evidence; off by default so build caches and harness-rewritten "
            "settings do not revert a review turn"
        ),
    ),
    RunFlag(
        dest="external_write_root",
        option_strings=("--external-write-root",),
        action="append",
        help=(
            "Authorize implementation writes beneath an existing external data "
            "directory; repeat for several (repository and control-plane guards "
            "still apply)"
        ),
    ),
    RunFlag(
        dest="allow_external_changes",
        option_strings=("--allow-external-changes",),
        action="append",
        help=(
            "Registered repository alias someone else may change while this run "
            "works; repeat for several. A change there during a turn that does "
            "not write the alias is recorded, not a scope violation, and the "
            "worker's own file-edit tools are refused there where the harness "
            "supports a pre-tool hook"
        ),
    ),
    RunFlag(
        dest="commit_mode",
        option_strings=("--commit-per-session",),
        action="store_const",
        const="per-session",
        mutex_group="commit",
        help="Run 'asl commit --yes --no-verify' after each completed session",
    ),
    RunFlag(
        dest="commit_mode",
        option_strings=("--commit-at-end",),
        action="store_const",
        const="end",
        mutex_group="commit",
        help="Run 'asl commit --yes --no-verify' once after all sessions complete",
    ),
    RunFlag(
        dest="state_dir",
        option_strings=("--state-dir",),
        metavar="DIR",
        help="Override operational state directory",
    ),
    RunFlag(
        dest="note",
        option_strings=("--note",),
        metavar="TEXT",
        help="Reference note to show in run status and final output",
    ),
    RunFlag(
        dest="unsafe_bypass",
        option_strings=("--unsafe-bypass",),
        action="store_true",
        cli_default=True,
        help=(
            "Use harness-specific bypass flags for sandbox and approval "
            "prompts (default)"
        ),
    ),
    RunFlag(
        dest="unsafe_bypass",
        option_strings=("--no-unsafe-bypass",),
        action="store_false",
        cli_default=True,
        help="Use the harness default sandbox and approval behavior",
    ),
    RunFlag(
        dest="no_mailbox",
        option_strings=("--no-mailbox",),
        action="store_true",
        cli_default=False,
        help=(
            "Disable live mailbox guidance and question/reply handling even "
            "when a mailbox or fresh supervisor lease exists"
        ),
    ),
    RunFlag(
        dest="json",
        option_strings=("--json",),
        action="store_true",
        cli_default=False,
        help="Print machine-readable JSON output",
    ),
    RunFlag(
        dest="dry_run",
        option_strings=("--dry-run",),
        action="store_true",
        cli_default=False,
        help="Validate inputs and show planned work without invoking a harness",
    ),
    RunFlag(
        dest="allow_not_loop_ready",
        option_strings=("--allow-not-loop-ready",),
        action="store_true",
        cli_default=False,
        help=(
            "Run past a failing readiness gate instead of pausing. Without "
            "it a draft or reviewed marker or a missing progress journal is "
            "repaired automatically when nothing else blocks; with it that "
            "repair is skipped and other red findings are waved through "
            "(still reported), except a plan reaching beyond its bound root"
        ),
    ),
    RunFlag(
        dest="resume",
        option_strings=("--resume",),
        action="store_true",
        cli_default=False,
        help=(
            "Rehydrate the harness, model, effort, and other flags from the "
            "run_config persisted in this plan's state.json; flags passed "
            "explicitly still win. Pass --state-dir too when the original run "
            "used one"
        ),
    ),
    RunFlag(
        dest="fresh_conversation",
        option_strings=("--fresh-conversation",),
        action="store_true",
        cli_default=False,
        help=(
            "Authorize exactly one fresh harness conversation when the saved "
            "one cannot be resumed; files and outstanding feedback are "
            "retained and the turn opens with recovery context. The "
            "authorization is consumed by the first turn that needs it and is "
            "never persisted, rehydrated by --resume, or replayed by a "
            "supervisor retry"
        ),
    ),
    RunFlag(
        dest="reply",
        option_strings=("--reply",),
        mutex_group="reply",
        help=(
            "Resume the latest paused session with an inline reply; the "
            "text is sent as the operator answer for the first resumed turn"
        ),
    ),
    RunFlag(
        dest="reply_stdin",
        option_strings=("--reply-stdin",),
        action="store_true",
        cli_default=False,
        mutex_group="reply",
        help=(
            "Read the operator reply from stdin instead of --reply, so the "
            "text never appears in argv; behaves identically to --reply TEXT "
            "otherwise"
        ),
    ),
)
