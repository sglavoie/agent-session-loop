"""Shared completion-contract text builder for the core parser tests."""

from __future__ import annotations


def _contract_text(json_block: str, *, fence: str = "```") -> str:
    return "\n".join(
        [
            "## Completion Contract",
            "",
            "### Done when",
            "- something",
            "",
            "### Verify",
            "",
            f"{fence}json",
            json_block,
            fence,
            "",
            "## Handoff",
            "- **Status**: pending",
        ]
    )
