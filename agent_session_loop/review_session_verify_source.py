"""The executable text of the generated review gates.

``GENERATED_REVIEW_VERIFY_SOURCE`` and
``GENERATED_REVIEW_ARTIFACT_VERIFY_SOURCE`` run as ``python3 -c`` inside the
plan directory, where no package import is available, so they duplicate a
structural subset of :mod:`agent_session_loop.review` on purpose.
:mod:`agent_session_loop.review_session_contract` renders them into the gate
recipe and stamps their provenance. ``tests/test_asl_review_session_contract.py``
pins both sources against fixtures captured from the pre-move runner.
"""

from __future__ import annotations

from . import contracts, review, verification_diagnostics

# Every rejection in the generated review gates leaves through ``fail``, which
# writes one structured JSON line to stderr before exiting 1. A predicate that
# exited silently told an operator only that some `python3 -c` script returned
# 1, which is the whole failure surface these gates used to expose. ``CHECK``
# is the gate's own contract name and every ``reason`` is a literal from a
# closed vocabulary, which is what the parser holds the line to; the marker is
# only its first filter, and none of the three is what authenticates the line —
# ``_authenticated_generated_review_contract`` is. Adding a reason here means
# adding it to
# ``verification_diagnostics.GENERATED_GATE_REASONS`` — a test extracts this source and
# pins the two equal.
VALIDATOR_FAIL_HELPER = (
    "def fail(reason, **detail):",
    "    detail.update(check=CHECK, reason=reason, "
    f"{verification_diagnostics.FAILURE_DIAGNOSTIC_MARKER_KEY}="
    f"{verification_diagnostics.FAILURE_DIAGNOSTIC_MARKER_VALUE!r})",
    "    sys.stderr.write(json.dumps(detail, sort_keys=True) + '\\n')",
    "    sys.exit(1)",
)

GENERATED_REVIEW_VERIFY_SOURCE = "\n".join(
    [
        "import json, pathlib, re, sys",
        "CHECK = 'final-review-output-evidence-based'",
        *VALIDATOR_FAIL_HELPER,
        f"review_path = pathlib.Path({review.FINAL_REVIEW_FILENAME!r})",
        "try:",
        "    text = review_path.read_text(encoding='utf-8')",
        "except OSError as error:",
        "    fail('review-output-unreadable', path=str(review_path), error=str(error))",
        "if not text.strip(): fail('review-output-empty', path=str(review_path))",
        (
            "heading_re = re.compile("
            "r'(?im)^\\s{0,3}#{1,6}\\s+"
            r"(?:Findings?|Risks?|Concerns?|Assessment|Review|Summary)\b"
            r"|^\s*(?:Findings?|Risks?|Concerns?|Assessment|Review|Summary)\s*:\s*$'"
            ")"
        ),
        "if heading_re.search(text) is None: fail('missing-required-heading')",
        (
            "path_re = re.compile("
            r"r'(?<![\w./-])(?:[A-Za-z0-9_.-]+/)+(?:[A-Za-z0-9_.-]+)(?::\d+)?"
            r"|(?<![\w./-])(?:[A-Za-z0-9_.-]+\."
            r"(?:py|md|txt|json|toml|yaml|yml|js|ts|tsx|jsx|css|html|rst|sh|sql|ini|cfg|lock))"
            r"(?:[:#][A-Za-z0-9_.-]+)?(?::\d+)?'"
            ")"
        ),
        "refs = {match.group(0).rstrip('.,);]') for match in path_re.finditer(text)}",
        "nonempty_lines = [line.strip() for line in text.splitlines() if line.strip()]",
        "status_lines = [line.strip() for line in text.splitlines() if "
        "line.strip().startswith('Status:')]",
        "if len(status_lines) != 1 or status_lines[0] != nonempty_lines[-1]: "
        "fail('status-line-not-final', status_line_count=len(status_lines), "
        "last_line=nonempty_lines[-1] if nonempty_lines else '')",
        "status = status_lines[0]",
        "def require_evidence():",
        "    if len(refs) < 3: fail('insufficient-path-evidence', "
        "path_reference_count=len(refs), required=3)",
        "    sys.exit(0)",
        f"if status == {review.REVIEW_STATUS_ALL_CLEAR!r}: require_evidence()",
        (
            "match = re.fullmatch("
            "r'Status: ([0-9]+) Findings "
            r"\(([0-9]+) high, ([0-9]+) med, ([0-9]+) low\)', "
            "status)"
        ),
        "if match is None: fail('status-line-malformed', status=status)",
        "total, high, med, low = (int(value) for value in match.groups())",
        "if total <= 0 or high + med + low != total: "
        "fail('status-tally-inconsistent', total=total, high=high, med=med, low=low)",
        "require_evidence()",
    ]
)


# Standalone consistency gate for the structured review artifact. Runs as a
# `python3 -c` contract check inside the plan directory (no package import
# available there), so it mirrors the structural subset of
# ``review.parse_review_artifact``: the artifact must exist, parse, carry the
# supported version, and agree with the ``final-review.md`` status line on
# outcome and severity totals; every finding must carry every required key.
# The runner's post-verification verdict gate re-validates the artifact in
# depth through the shared module.
GENERATED_REVIEW_ARTIFACT_VERIFY_SOURCE = "\n".join(
    [
        "import json, pathlib, re, sys",
        "CHECK = 'final-review-artifact-consistent'",
        *VALIDATOR_FAIL_HELPER,
        # Mirrored from the contract parser so a finding's checks are held to
        # exactly what the repair session they materialize will accept.
        "ALLOWED_CHECK_KEYS = "
        + repr(
            {
                check_type: sorted(keys)
                for check_type, keys in sorted(contracts._ALLOWED_CHECK_KEYS.items())
            }
        ),
        "CHECK_SEMANTICS = "
        + repr(dict(sorted(contracts.CHECK_PRESENCE_SEMANTICS.items()))),
        (
            "md = pathlib.Path("
            f"{review.FINAL_REVIEW_FILENAME!r}).read_text(encoding='utf-8')"
        ),
        f"path = pathlib.Path({review.FINAL_REVIEW_ARTIFACT_FILENAME!r})",
        "if not path.is_file(): fail('artifact-missing', path=str(path))",
        "try:",
        "    artifact = json.loads(path.read_text(encoding='utf-8'))",
        "except ValueError as error:",
        "    fail('artifact-unparsable', path=str(path), error=str(error))",
        "if not isinstance(artifact, dict): "
        "fail('artifact-not-object', type=type(artifact).__name__)",
        f"EXPECTED_VERSION = {review.REVIEW_ARTIFACT_VERSION}",
        "if artifact.get('version') != EXPECTED_VERSION: "
        "fail('artifact-version-unsupported', version=artifact.get('version'), "
        "expected=EXPECTED_VERSION)",
        "outcome = artifact.get('outcome')",
        "findings = artifact.get('findings')",
        "if outcome not in ('all-clear', 'findings'): "
        "fail('artifact-outcome-invalid', outcome=outcome)",
        "if not isinstance(findings, list): "
        "fail('artifact-findings-not-list', type=type(findings).__name__)",
        (
            "required = ('id', 'severity', 'title', 'evidence', 'explanation',"
            " 'repair_group', 'done_criteria', 'verification_checks')"
        ),
        "tally = {'high': 0, 'med': 0, 'low': 0}",
        "for index, finding in enumerate(findings):",
        "    if not isinstance(finding, dict): "
        "fail('finding-not-object', index=index, type=type(finding).__name__)",
        "    missing = [key for key in required if not finding.get(key)]",
        "    if missing: fail('finding-missing-keys', index=index, "
        "finding_id=finding.get('id'), missing=missing)",
        "    if finding['severity'] not in tally: "
        "fail('finding-severity-invalid', index=index, "
        "finding_id=finding.get('id'), severity=finding['severity'])",
        "    tally[finding['severity']] += 1",
        "    entries = finding.get('verification_checks')",
        "    if not isinstance(entries, list) or not entries: "
        "fail('finding-verification-checks-empty', index=index, "
        "finding_id=finding.get('id'))",
        "    for position, entry in enumerate(entries):",
        "        if not isinstance(entry, dict): "
        "fail('verification-check-not-object', index=index, "
        "finding_id=finding.get('id'), check_index=position, "
        "type=type(entry).__name__)",
        "        allowed = ALLOWED_CHECK_KEYS.get(entry.get('type'))",
        # An unrecognized check type stays the deep validation's to reject, so
        # this gate keeps mirroring a subset of the shared module rather than
        # racing it to the same verdict from a shallower reading.
        "        if allowed is None: continue",
        "        unknown = sorted(key for key in entry if key not in allowed)",
        "        if unknown: fail('verification-check-unknown-keys', "
        "index=index, finding_id=finding.get('id'), check_index=position, "
        "check_name=entry.get('name'), unknown=unknown, allowed=allowed, "
        "semantics=CHECK_SEMANTICS.get(entry.get('type'), ''))",
        "if (outcome == 'findings') != bool(findings): "
        "fail('artifact-outcome-findings-mismatch', outcome=outcome, "
        "finding_count=len(findings))",
        ("nonempty = [line.strip() for line in md.splitlines() if line.strip()]"),
        "status = nonempty[-1] if nonempty else ''",
        f"if status == {review.REVIEW_STATUS_ALL_CLEAR!r}:",
        "    if outcome != 'all-clear': "
        "fail('status-outcome-mismatch', status=status, outcome=outcome)",
        "    sys.exit(0)",
        (
            "match = re.fullmatch(r'Status: ([0-9]+) Findings "
            r"\(([0-9]+) high, ([0-9]+) med, ([0-9]+) low\)', status)"
        ),
        "if match is None: fail('status-line-malformed', status=status)",
        "total, high, med, low = (int(value) for value in match.groups())",
        "if outcome != 'findings': "
        "fail('status-outcome-mismatch', status=status, outcome=outcome)",
        "if len(findings) != total: fail('status-total-mismatch', "
        "status_total=total, finding_count=len(findings))",
        "if tally['high'] != high or tally['med'] != med or tally['low'] != low: "
        "fail('status-tally-mismatch', status_tally={'high': high, 'med': med, "
        "'low': low}, artifact_tally=tally)",
        "sys.exit(0)",
    ]
)
