"""Managed-block span detection, collapsing and validation for ``startup_context``."""

from __future__ import annotations

from collections.abc import Sequence

from .startup_context_card import (
    CARD_HEADING,
    CARD_RESIDUE_PREFIXES,
    END_MARKER,
    START_MARKER_PREFIX,
)


def _is_boundary(line: str) -> bool:
    """Report whether ``line`` starts content an orphaned card body cannot own."""
    return line.startswith("#") or line.startswith("<!--")


def _is_card_residue(line: str) -> bool:
    """Report whether ``line`` is structurally specific to the startup card."""
    stripped = line.strip()
    if stripped == CARD_HEADING:
        return True
    if stripped.startswith("## ") and not stripped.startswith("### "):
        heading = stripped[3:].strip().casefold()
        if "asl" in heading and heading.startswith("asl supervis"):
            return True
    return stripped.startswith(CARD_RESIDUE_PREFIXES)


def _orphan_span_end(lines: Sequence[str], start: int) -> int:
    """Return the last line of the card body under an unterminated start marker.

    A damaged or missing card heading is recoverable when the following prose
    still carries a card-specific structural signal. The candidate runs to the
    last card-specific line before the next heading or HTML comment, so
    neighbouring generated blocks, unrelated sections, and the operator's own
    prose written directly after the card are never absorbed. When the body
    cannot be identified the span is the marker line alone and any recognizable
    residue is left for ``block_problem`` to reject.
    """
    if start + 1 >= len(lines):
        return start

    candidate_start = start + 1
    end = start
    scan_start = candidate_start
    if lines[candidate_start].startswith("#"):
        # A heading directly under the marker is the card's, damaged or not,
        # once card prose below it confirms that.
        scan_start += 1
    elif _is_boundary(lines[candidate_start]):
        return start

    for index in range(candidate_start, len(lines)):
        line = lines[index]
        if index >= scan_start and _is_boundary(line):
            break
        if _is_card_residue(line):
            end = index
    if end == start:
        return start
    return end


def _span_end(lines: Sequence[str], start: int) -> int:
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line == END_MARKER:
            return index
        if line.startswith(START_MARKER_PREFIX):
            break
    return _orphan_span_end(lines, start)


def _block_spans(lines: Sequence[str]) -> list[tuple[int, int]]:
    """Return inclusive line spans of managed blocks, malformed markers included.

    A start marker is recognized by its prefix alone, so a corrupted digest is
    still treated as a managed block rather than as unrelated text. A start
    marker pairs only with an end marker that precedes any later start marker;
    with no such end marker the span covers the orphaned card body when that
    body can be safely identified, and otherwise the marker line alone. A stray
    end marker spans its own line only.
    """
    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith(START_MARKER_PREFIX):
            end = _span_end(lines, index)
            spans.append((index, end))
            index = end + 1
            continue
        if line == END_MARKER:
            spans.append((index, index))
        index += 1
    return spans


def managed_blocks(text: str) -> list[str]:
    """Return every managed block in ``text``, malformed ones included."""
    lines = text.split("\n")
    return ["\n".join(lines[start : end + 1]) for start, end in _block_spans(lines)]


def apply_block(text: str, block: str) -> str:
    """Collapse every managed block into one canonical block.

    All bytes outside the managed blocks are preserved, including trailing
    blank lines at end of file; only blank lines directly around the block are
    normalized so the result is idempotent.
    """
    trailing_newlines = len(text) - len(text.rstrip("\n"))
    if text == "":
        # Newly created generated files follow the repository's text-file
        # convention even though there are no pre-existing bytes to preserve.
        trailing_newlines = 1
    body = text[:-trailing_newlines] if trailing_newlines else text
    lines = body.split("\n") if body else []

    spans = _block_spans(lines)
    if spans:
        head = lines[: spans[0][0]]
        managed = {index for start, end in spans for index in range(start, end + 1)}
        tail = [
            line
            for index, line in enumerate(lines)
            if index > spans[0][1] and index not in managed
        ]
    else:
        head = list(lines)
        tail = []

    while head and not head[-1].strip():
        head.pop()
    while tail and not tail[0].strip():
        tail.pop(0)

    rendered = list(head)
    if head:
        rendered.append("")
    rendered.extend(block.split("\n"))
    if tail:
        rendered.append("")
        rendered.extend(tail)
    return "\n".join(rendered) + ("\n" * trailing_newlines)


def _card_text_outside_blocks(text: str) -> bool:
    """Report whether card prose survives outside every managed block."""
    lines = text.split("\n")
    managed = {
        index for start, end in _block_spans(lines) for index in range(start, end + 1)
    }
    return any(
        _is_card_residue(line)
        for index, line in enumerate(lines)
        if index not in managed
    )


def block_problem(text: str, expected_block: str) -> str | None:
    """Describe why ``text`` fails to carry exactly one ``expected_block``."""
    expected_marker = expected_block.split("\n", 1)[0]
    blocks = managed_blocks(text)
    if not blocks:
        return f"is missing the ASL startup block {expected_marker}"
    if len(blocks) > 1:
        return (
            f"carries {len(blocks)} ASL startup blocks; "
            f"expected exactly one {expected_marker}"
        )
    found = blocks[0]
    if found == expected_block:
        if _card_text_outside_blocks(text):
            return (
                "carries ASL card text outside "
                f"{expected_marker}; remove the unmanaged copy"
            )
        return None
    if found.split("\n", 1)[0] == expected_marker:
        return f"carries a modified ASL block body under {expected_marker}"
    return f"carries a stale ASL block; expected {expected_marker}"
