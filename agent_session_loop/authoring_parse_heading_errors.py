"""Diagnostics for malformed source session headings."""

from __future__ import annotations

import re

from .authoring_source_models import (
    _ATX_CLOSING_MARKER_RE,
    _SESSION_HEADING_PREFIX_RE,
    _SOURCE_SESSION_ID_RE,
    _TITLE_SEPARATORS,
    LINT_DANGLING_TITLE_SEPARATOR,
    LINT_INVALID_SESSION_ID,
    LINT_MALFORMED_HEADING,
    LINT_MALFORMED_TITLE,
    LINT_MISSING_ID_WHITESPACE,
    LINT_MISSING_SESSION_ID,
    LINT_NON_NUMERIC_SESSION_ID,
    LINT_PUNCTUATION_FREE_TITLE,
    LINT_SESSION_ID_SUFFIX,
    LINT_UNSUPPORTED_TITLE_SEPARATOR,
    LINT_ZERO_ID_COMPONENT,
    SourceHeadingError,
)
from .plans_session_ids import SessionId


def _source_heading_error(
    line_number: int, reason: str, line: str, *, category: str
) -> SourceHeadingError:
    """Build a line-specific malformed source-heading error."""
    return SourceHeadingError(
        line_number=line_number, category=category, source_line=line, reason=reason
    )


def _canonicalize_source_session_id(
    raw_id: str, *, line_number: int, line: str
) -> SessionId:
    """Canonicalize a source-only, optionally padded dotted session ID."""
    if _SOURCE_SESSION_ID_RE.fullmatch(raw_id) is None:
        raise _source_heading_error(
            line_number,
            f"invalid session id {raw_id!r}; expected dotted decimal components",
            line,
            category=LINT_INVALID_SESSION_ID,
        )

    components = tuple(int(component) for component in raw_id.split("."))
    if any(component == 0 for component in components):
        raise _source_heading_error(
            line_number,
            f"zero-valued session id component in {raw_id!r}; components must be "
            f"positive",
            line,
            category=LINT_ZERO_ID_COMPONENT,
        )
    return SessionId(components)


def _raise_malformed_session_heading(line: str, line_number: int) -> None:
    """Raise the most specific diagnostic for a detected malformed candidate."""
    without_closing_marker = _ATX_CLOSING_MARKER_RE.sub("", line)
    prefix = _SESSION_HEADING_PREFIX_RE.match(without_closing_marker)
    if prefix is None:  # Defensive: callers first use the candidate detector.
        raise _source_heading_error(
            line_number,
            "malformed session heading",
            line,
            category=LINT_MALFORMED_HEADING,
        )

    after_token = prefix.group("rest")
    if not after_token or after_token[0] not in " \t":
        raise _source_heading_error(
            line_number,
            "invalid session id; expected whitespace and a positive dotted decimal id",
            line,
            category=LINT_MISSING_ID_WHITESPACE,
        )

    payload = after_token.lstrip(" \t")
    if not payload:
        raise _source_heading_error(
            line_number,
            "invalid session id; session id is missing",
            line,
            category=LINT_MISSING_SESSION_ID,
        )

    numeric_prefix = re.match(r"[0-9.]+", payload)
    if numeric_prefix is None:
        raw_id = re.split(r"[ \t:–—-]", payload, maxsplit=1)[0]
        raise _source_heading_error(
            line_number,
            f"invalid session id {raw_id!r}; expected dotted decimal components",
            line,
            category=LINT_NON_NUMERIC_SESSION_ID,
        )

    raw_id = numeric_prefix.group(0)
    suffix = payload[numeric_prefix.end() :]
    if suffix and suffix[0] not in " \t" and suffix[0].isalnum():
        malformed_token = re.split(r"[ \t:–—-]", payload, maxsplit=1)[0]
        raise _source_heading_error(
            line_number,
            f"invalid session id {malformed_token!r}; expected dotted decimal "
            f"components",
            line,
            category=LINT_SESSION_ID_SUFFIX,
        )

    _canonicalize_source_session_id(raw_id, line_number=line_number, line=line)
    suffix = suffix.lstrip(" \t")
    if not suffix:
        # A valid bare ID would have matched. This path is only reachable for
        # defensive completeness if the valid matcher and diagnostic parser
        # diverge.
        raise _source_heading_error(
            line_number,
            "malformed session heading after session id",
            line,
            category=LINT_MALFORMED_HEADING,
        )

    separator = suffix[0]
    if separator in _TITLE_SEPARATORS:
        if not suffix[1:].strip(" \t"):
            raise _source_heading_error(
                line_number,
                f"dangling title separator {separator!r}; a non-empty title is "
                f"required",
                line,
                category=LINT_DANGLING_TITLE_SEPARATOR,
            )
        raise _source_heading_error(
            line_number,
            "malformed session title",
            line,
            category=LINT_MALFORMED_TITLE,
        )

    if separator.isalnum():
        raise _source_heading_error(
            line_number,
            "punctuation-free title suffix; use ':', '-', '–', or '—' before the title",
            line,
            category=LINT_PUNCTUATION_FREE_TITLE,
        )
    raise _source_heading_error(
        line_number,
        f"unsupported title separator {separator!r}; use ':', '-', '–', or '—'",
        line,
        category=LINT_UNSUPPORTED_TITLE_SEPARATOR,
    )
