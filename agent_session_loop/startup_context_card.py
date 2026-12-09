"""Startup card constants, targets and block rendering for ``startup_context``."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from . import install_verify_common, supervisor_guide

COMMAND_NAME = "startup-context"

START_MARKER_PREFIX = "<!-- ASL_CONTEXT_START"

END_MARKER = "<!-- ASL_CONTEXT_END -->"

#: First line of every rendered card body. It is the only structural signal that
#: identifies card prose that has escaped its markers.
CARD_HEADING = "## ASL Supervision"

#: Card-only prose and command labels used to recognize residue after a marker
#: or heading is damaged. These signals are deliberately narrower than a bare
#: ``asl`` mention so unrelated startup instructions remain unmanaged.
CARD_RESIDUE_PREFIXES: tuple[str, ...] = (
    "Supervising an `asl run` starts here.",
    "Run the route command for anything not listed",
    "- Route: `asl ",
    "- Skill:",
    "- Reference:",
    "- supervise: `asl ",
    "- reply: `asl ",
    "- guidance: `asl ",
    "- status: `asl ",
)

#: Operations lifted from the guide model onto the card, in card order.
CARD_OPERATIONS: tuple[str, ...] = ("supervise", "reply", "guidance", "status")

REFERENCE_PATH = "skills/asl/references/supervisor-context.md"

#: Path of the generated reference relative to an installed skill directory.
INSTALLED_REFERENCE_PATH = "asl/references/supervisor-context.md"

#: The reference is shared by every harness, so it lists all of them.
REFERENCE_HARNESS = supervisor_guide.AUTO_HARNESS

#: Rendering never consults the ambient environment: generated files must be a
#: pure function of the guide model.
RENDER_ENV: Mapping[str, str] = {}

#: The command that creates a missing context file and refreshes a stale one.
#: ``./install.py`` alone links skills but never renders the card.
SYNC_REMEDY = "just sync-skills"


@dataclass(frozen=True)
class ContextTarget:
    """One startup-context file, addressed relative to a home directory."""

    installed_path: str
    harness: str


#: Every harness that loads a rendered card at session start.
CONTEXT_HARNESSES: tuple[str, ...] = tuple(install_verify_common.CONTEXT_FILES)


def context_targets(
    roots: Iterable[install_verify_common.HarnessRoot],
) -> tuple[ContextTarget, ...]:
    """Return the context file of every discovered root whose harness has one.

    Only roots that already exist are passed in (see
    ``install_verify_common.discover_harness_roots``), so rendering never
    creates a harness configuration directory.
    """
    targets: list[ContextTarget] = []
    for root in roots:
        context_file = root.context_file
        if context_file is not None:
            targets.append(ContextTarget(context_file, root.harness))
    return tuple(targets)


def card_lines(payload: Mapping[str, Any]) -> list[str]:
    """Build the card body from the guide model."""
    invocations = payload["skills"][0]["invocations"]
    if len(invocations) == 1:
        (invocation,) = invocations.values()
        skill_line = f"- Skill: `{invocation}`"
    else:
        rendered = "; ".join(
            f"{harness} `{invocation}`" for harness, invocation in invocations.items()
        )
        skill_line = f"- Skill: {rendered}"

    commands = {
        operation["name"]: operation["command"] for operation in payload["operations"]
    }
    lines = [
        CARD_HEADING,
        "",
        "Supervising an `asl run` starts here. The `supervise` command below is the",
        "loop: run it first, reissue it after every IDLE, and stop on DONE or LOST.",
        "Run the route command for anything not listed - the detached helper launch,",
        "`asl inbox resolve`, and which leaf `--help` to read - and load the full",
        "skill only when the route is not enough.",
        "",
        "- Route: `asl supervisor-guide` (add `--json` for the same model as data).",
        skill_line,
        f"- Reference: `{INSTALLED_REFERENCE_PATH}` under the skills directory.",
    ]
    lines.extend(f"- {name}: `{commands[name]}`" for name in CARD_OPERATIONS)
    return lines


def _digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]


def render_block(harness: str) -> str:
    """Render the marked card block for one harness, without a trailing newline."""
    payload = supervisor_guide.guide_payload(harness=harness, env=RENDER_ENV)
    body = "\n".join(card_lines(payload))
    return f"{START_MARKER_PREFIX} {_digest(body)} -->\n{body}\n{END_MARKER}"


def start_marker(harness: str) -> str:
    """Return the current start marker for one harness."""
    return render_block(harness).split("\n", 1)[0]
