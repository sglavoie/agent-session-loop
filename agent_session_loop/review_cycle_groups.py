"""Name the repair groups a review verdict declared."""

from __future__ import annotations

from typing import Any

from . import review_repair


def _declared_repair_groups(
    findings: tuple[dict[str, Any], ...],
) -> list[dict[str, Any]]:
    """Return the verdict's repair groups in first-appearance order.

    This is the grouping the review declared, not a plan of children: it names
    each group and the findings in it, and no repair session id.
    """
    return [
        {
            "repair_group": group,
            "finding_ids": [str(finding.get("id")) for finding in group_findings],
        }
        for group, group_findings in review_repair.group_findings_by_repair_group(
            findings
        )
    ]
