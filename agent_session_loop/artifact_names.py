"""Filesystem-safe, collision-resistant artifact stem derivation."""

from __future__ import annotations

import hashlib
import re

_UNSAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_DEFAULT_ARTIFACT_NAME = "output"

# Hex digits of the SHA-256 digest appended to a lossy-sanitized stem. The
# full 64-character digest is used because short prefixes collide in practice
# (e.g. "a$%#:??/b-stdout" and "a%%#%$:/b-stdout" share the first 8 hex
# chars), and a collision silently overwrites the other check's artifact.
_ARTIFACT_DIGEST_CHARS = 64

# Per-component filename byte limit on the filesystems we target (NAME_MAX).
_MAX_FILENAME_COMPONENT_BYTES = 255

# The longest generated form of a stem is the atomic-write temp name of its
# gzip artifact, ``.{stem}.gz.tmp``; reserve those decoration bytes so the
# stem itself can never push a component past the limit.
_ARTIFACT_STEM_MAX_BYTES = _MAX_FILENAME_COMPONENT_BYTES - (
    len(".") + len(".gz") + len(".tmp")
)

# Budget for the human-readable prefix of a digest-suffixed stem: the stem
# budget minus the ``-{digest}`` suffix.
_ARTIFACT_PREFIX_MAX_BYTES = _ARTIFACT_STEM_MAX_BYTES - (
    len("-") + _ARTIFACT_DIGEST_CHARS
)


def sanitize_artifact_name(name: str) -> str:
    """Reduce ``name`` to a safe, single-path-segment artifact stem.

    Path separators, ``..`` sequences, and other unsafe characters collapse to
    ``-``; leading/trailing dots and dashes are stripped so the result cannot
    collide with the ``.<name>.tmp`` temp files or escape its directory. Falls
    back to ``output`` when nothing usable remains.
    """
    collapsed = _UNSAFE_NAME_RE.sub("-", name.strip())
    trimmed = collapsed.strip("-._")
    return trimmed or _DEFAULT_ARTIFACT_NAME


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Truncate ``text`` to at most ``max_bytes`` encoded UTF-8 bytes.

    The cut never splits a multi-byte sequence: any incomplete trailing
    sequence produced by the byte slice is dropped rather than decoded.
    """
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def derive_artifact_stem(name: str | None) -> str:
    """Return a collision-resistant, filesystem-safe artifact stem for ``name``.

    When :func:`sanitize_artifact_name` is lossless and the stem fits the
    per-component filename byte budget (including its ``.gz`` extension and
    atomic-write ``.{stem}.gz.tmp`` decoration), the stem is ``name`` itself,
    preserving the established ``{check}-stdout`` naming for safe names.
    Otherwise — sanitization rewrote or dropped characters, or the name is too
    long to store as-is — distinct names could collapse to one stem, so the
    readable prefix is byte-capped and the full SHA-256 hex digest of the
    original name is appended to keep distinct names on distinct paths. The
    digest covers the untruncated original, so distinct over-long names still
    derive distinct stems. The derivation is idempotent: applying it to its
    own output returns the output unchanged.

    Live verification and state compaction must both derive failure-artifact
    paths through this function so their names agree for the same check name.
    """
    raw = name or _DEFAULT_ARTIFACT_NAME
    sanitized = sanitize_artifact_name(raw)
    if sanitized == raw and len(sanitized.encode("utf-8")) <= _ARTIFACT_STEM_MAX_BYTES:
        return sanitized
    prefix = _truncate_utf8(sanitized, _ARTIFACT_PREFIX_MAX_BYTES)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"{prefix}-{digest[:_ARTIFACT_DIGEST_CHARS]}"
