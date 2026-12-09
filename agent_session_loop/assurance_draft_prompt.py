"""The drafting prompt and the validation of the reply it asks for."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .assurance_draft_models import (
    MAX_DRAFT_BYTES,
    REASON_MALFORMED_OUTPUT,
    REQUIRED_SECTIONS,
    DraftError,
)
from .assurance_models_primitives import (
    canonical_json_bytes,
)
from .contract_models import fenced_line_flags

_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*(\S*)[ \t]*$")


DRAFT_PROMPT_TEMPLATE = """\
You are drafting an improvement proposal for one issue in the agent-session-loop
(ASL) assurance inbox. You are writing a document for a human to read and
decide on. Nothing you write is executed, and you are not implementing anything.

Order of work, which is not optional:

1. Read the issue record below: its finding, its whole observation history, its
   dispositions, and any proposal already drafted for it.
2. Open the evidence it references. Each affected run names its run directory
   and the artifacts inside it, such as `supervisor-audit.md` and
   `supervisor-audit-input.json`.
3. Only then read ASL source to work out what would have to change.

You have read access to exactly these directories and nothing else:

{read_roots}

Prohibited, without exception:

- Editing, creating, moving, or deleting any file, anywhere. You have read
  access only, and the directories above are fingerprinted before and after this
  turn; any change refuses the draft outright.
- Running any command: no `asl split`, `asl prepare`, `asl preflight`,
  `asl expand-ingest`, `asl run`, no git commit, no tests, no implementation.
- Applying the change you are proposing. A proposal is the deliverable.

Answer with the Markdown document itself and nothing else — no preamble, no
closing remarks, and do not wrap the document in a code fence. It must contain
these five ATX headings, once each, spelled exactly like this:

{section_list}

What each section is for:

- Summary: what you propose, in a few sentences a maintainer can act on.
- Problem and Evidence: what is actually wrong, with every claim tied to a
  specific artifact, locator, or source location you read.
- Proposed Changes: the concrete change, by file and by behavior. Say what the
  new invariant is, not merely that something should be improved.
- Test Plan: how a maintainer would prove the change works and that the
  original defect can no longer happen.
- Assumptions: what you could not verify, and what would invalidate the
  proposal if it turned out to be false.

Issue record:

```json
{brief}
```
"""


def build_draft_prompt(brief: Mapping[str, Any], *, read_roots: Sequence[Path]) -> str:
    """Render the prompt for the single drafting turn."""
    return DRAFT_PROMPT_TEMPLATE.format(
        read_roots="\n".join(f"- {root}" for root in read_roots),
        section_list="\n".join(f"- ## {name}" for name in REQUIRED_SECTIONS),
        brief=canonical_json_bytes(dict(brief)).decode("utf-8").strip(),
    )


# ---------------------------------------------------------------------------
# What comes back
# ---------------------------------------------------------------------------


def _unwrap_single_fence(lines: list[str]) -> list[str]:
    """Unwrap a reply that is one fenced block holding the whole document.

    A harness that fences its answer is answering the contract in a wrapper, not
    failing it. Unwrapping exactly one outer fence is the whole tolerance:
    anything else is judged as written.
    """
    if len(lines) < 2:
        return lines
    opening = _FENCE_RE.match(lines[0])
    closing = _FENCE_RE.match(lines[-1])
    if opening is None or closing is None:
        return lines
    if opening.group(1)[0] != closing.group(1)[0] or closing.group(2):
        return lines
    if opening.group(2).lower() not in {"", "markdown", "md"}:
        return lines
    return lines[1:-1]


def _normalize_heading(text: str) -> str:
    return " ".join(text.split()).rstrip(":").casefold()


def _headings(lines: Sequence[str]) -> list[str]:
    """Return the document's headings, ignoring anything inside a code fence."""
    found: list[str] = []
    for line, fenced in zip(lines, fenced_line_flags(lines), strict=True):
        if fenced:
            continue
        heading = _HEADING_RE.match(line)
        if heading is not None:
            found.append(_normalize_heading(heading.group(2)))
    return found


def validate_draft_markdown(text: str) -> str:
    """Return the proposal, or refuse the reply that was supposed to be one."""
    if not isinstance(text, str) or not text.strip():
        raise DraftError(REASON_MALFORMED_OUTPUT, "the drafter returned no output")
    if len(text.encode("utf-8")) > MAX_DRAFT_BYTES:
        raise DraftError(
            REASON_MALFORMED_OUTPUT,
            f"the drafter answered with more than the {MAX_DRAFT_BYTES}-byte cap "
            "on a proposal",
        )
    document = "\n".join(_unwrap_single_fence(text.strip().splitlines())).strip()
    if not document:
        raise DraftError(REASON_MALFORMED_OUTPUT, "the drafter returned no output")
    headings = _headings(document.splitlines())
    missing = [
        name
        for name in REQUIRED_SECTIONS
        if headings.count(_normalize_heading(name)) == 0
    ]
    if missing:
        raise DraftError(
            REASON_MALFORMED_OUTPUT,
            f"the proposal is missing the section(s) {', '.join(missing)}",
        )
    duplicated = [
        name
        for name in REQUIRED_SECTIONS
        if headings.count(_normalize_heading(name)) > 1
    ]
    if duplicated:
        raise DraftError(
            REASON_MALFORMED_OUTPUT,
            f"the proposal repeats the section(s) {', '.join(duplicated)}",
        )
    return f"{document}\n"
