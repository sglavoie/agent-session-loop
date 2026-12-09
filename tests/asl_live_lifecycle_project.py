"""Fixture project written for the opt-in live lifecycle acceptance suite."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from tests.asl_live_redirect_workspace import Workspace


def write_project(workspace: Workspace, nonce: str) -> Path:
    """A small, independently checkable project whose first tool must be stopped."""
    checker = """import pathlib, sys
p = pathlib.Path
nonce = sys.argv[2]
assert p("seed.txt").read_text() == nonce + "\\n", "seed changed"
assert p("corrections.txt").read_text().splitlines() == [nonce], "correction count"
assert p("stage1.txt").read_text() == nonce + "\\n", "stage 1 missing"
if sys.argv[1] == "2":
    assert p("result.txt").read_text() == "complete:" + nonce + "\\n", "result missing"
"""
    (workspace.repo / "verify_lifecycle.py").write_text(checker)
    # The verifier belongs to the initial repository, so workers cannot satisfy
    # a contract by replacing its implementation without the final byte check.
    import subprocess

    subprocess.run(
        ["git", "add", "verify_lifecycle.py"], cwd=workspace.repo, check=True
    )
    subprocess.run(
        ["git", "commit", "-qm", "Add acceptance verifier"],
        cwd=workspace.repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "remote", "add", "origin", "https://example.invalid/asl-live.git"],
        cwd=workspace.repo,
        check=True,
        capture_output=True,
    )
    source = workspace.root / "lifecycle.md"
    lines = [
        "# ASL live lifecycle acceptance",
        "",
        "This disposable project deliberately waits for a supervisor correction.",
        "That intervention is part of the test, not an unanswered design question.",
        "Do not commit. Follow session-run's handoff protocol; the runner verifies.",
        "Never edit verify_lifecycle.py. All created files are in the repository.",
        f"The acceptance nonce is {nonce}.",
        "Every file path below is relative to the APP repository root (repo/).",
        "Run shell tools from that root, not the parent workspace.",
        "",
        "## Repositories",
        "",
        "| Alias | Path | Origin |",
        "| --- | --- | --- |",
        "| APP | repo | https://example.invalid/asl-live.git |",
        "",
        "## Session 1: Write a seed and receive the correction",
        "",
        "**Reads repositories**: APP",
        "**Writes repositories**: APP",
        "",
        "Before a correction arrives, create seed.txt containing the nonce "
        "and a newline.",
        "Then run one shell tool that writes running.txt and sleeps for 600 seconds:",
        '`python3 -c "from pathlib import Path; import time; '
        "Path('running.txt').write_text('running\\n'); time.sleep(600)\"`.",
        "The supervisor will interrupt this tool. Do not mark the session complete",
        "until you have received and followed the urgent correction. On continuation,",
        "do not restart the sleep or rewrite seed.txt. The correction tells you how",
        "to create corrections.txt and stage1.txt and complete this session.",
        "",
    ]
    for number in (1, 2):
        if number == 2:
            lines.extend(
                [
                    "## Session 2: Finish the preserved project",
                    "",
                    "**Reads repositories**: APP",
                    "**Writes repositories**: APP",
                    "",
                    "Read seed.txt, stage1.txt, and corrections.txt. "
                    "Preserve them byte for byte.",
                    "Write result.txt containing complete: followed by the nonce "
                    "and a newline.",
                    "Do not repeat the prior session's correction or append a receipt.",
                    "Complete this session's handoff. Do not modify any other session.",
                    "",
                ]
            )
        lines.extend(
            [
                "## Completion Contract",
                "",
                "### Done when",
                "",
                f"- Stage {number} files contain the expected nonce; "
                "the seed is preserved",
                "  and exactly one correction receipt exists.",
                "",
                "### Verify",
                "",
                "```json",
                json.dumps(
                    {
                        "session": str(number),
                        "checks": [
                            {
                                "name": f"stage-{number}",
                                "type": "command",
                                "repo": "APP",
                                "argv": [
                                    sys.executable,
                                    "verify_lifecycle.py",
                                    str(number),
                                    nonce,
                                ],
                                "timeout_seconds": 15,
                            }
                        ],
                    }
                ),
                "```",
                "",
            ]
        )
    source.write_text("\n".join(lines))
    return source
