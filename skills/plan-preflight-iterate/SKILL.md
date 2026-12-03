---
name: plan-preflight-iterate
description: Guided Q&A repair of a split plan directory driven by `asl preflight --json` findings and their machine-readable repair hints. Asks targeted questions, applies edits, reruns preflight, and marks the plan loop-ready only after all checks are green.
allowed-tools: AskUserQuestion, Bash, Read, Edit, Write, Glob, Grep
disable-model-invocation: true
---

# Plan Preflight Iterate

## Purpose

Repair a split plan directory through an interactive Q&A loop driven by `asl preflight --json` output. Each red and yellow finding carries a stable `repair_hints` entry — `check_id`, `severity_hint`, `fix_category`, `message`, and `question_template` — produced by `agent_session_loop.preflight`. This skill turns those hints into targeted user questions, applies the resulting edits to session and manifest files, reruns preflight to confirm progress, and only marks the plan `loop-ready` once every check is green.

Use this skill before `asl run` whenever preflight is not green. The plan directory comes from `asl prepare` (or the by-hand `session-split` then `session-expand` route), and `asl run` executes it once it is loop-ready. This skill sits between the two, taking the plan from "not loop-ready" to "loop-ready"; after a repair that needs fresh validation evidence, rerun `asl prepare --resume <plan-dir>`.

## Input

The user provides a plan directory path. Optional flags pass through to `asl preflight`:

- `--cwd ROOT` — repository root for a legacy plan or common workspace root for a registered plan
- `--harness codex|claude|copilot` — harness to validate
- `--commit-per-session` or `--commit-at-end` — validate commit-mode prerequisites
- `--state-dir DIR` — override operational state directory
- `--max-pending-sessions N` — override the turn-budget pending-session cap

Determine `<skill-prefix>` once for the active harness and use it for every user-facing skill invocation you print:

- Codex: `$`
- Copilot and Claude: `/`
- Unknown harness: use the prefix from the user's invocation; if no prefix is visible, ask before printing a ready-to-paste skill invocation

Only prefix user-facing skill invocations. Do not prefix YAML names, skill directory paths, filenames, internal prose references to skill names, or shell commands that are not skill invocations.

When printing commands, substitute the resolved prefix; never print the literal `<skill-prefix>` placeholder.

Examples:

```
$plan-preflight-iterate ~/.local/share/agent-plans/9e3ab88dedcf-7d2caa1117db/
$plan-preflight-iterate ~/.local/share/agent-plans/9e3ab88dedcf-7d2caa1117db/ --cwd ~/code/myrepo --harness claude
$plan-preflight-iterate ~/.local/share/agent-plans/9e3ab88dedcf-7d2caa1117db/ --commit-per-session
$plan-preflight-iterate ~/.local/share/agent-plans/9e3ab88dedcf-7d2caa1117db/ --max-pending-sessions 40
/plan-preflight-iterate ~/.local/share/agent-plans/9e3ab88dedcf-7d2caa1117db/
/plan-preflight-iterate ~/.local/share/agent-plans/9e3ab88dedcf-7d2caa1117db/ --cwd ~/code/myrepo --harness claude
/plan-preflight-iterate ~/.local/share/agent-plans/9e3ab88dedcf-7d2caa1117db/ --commit-per-session
/plan-preflight-iterate ~/.local/share/agent-plans/9e3ab88dedcf-7d2caa1117db/ --max-pending-sessions 40
```

Reject malformed inputs and stop without changes:

- Missing plan directory argument
- Unknown flags
- More than one plan directory
- `--harness` with a value outside `codex`, `claude`, `copilot`
- Both `--commit-per-session` and `--commit-at-end` together
- `--max-pending-sessions` missing a positive integer value

## Instructions

### Step 1: Parse Input and Resolve Plan Directory

Parse the argument list. Verify the plan directory exists and contains `manifest.md`, `context.md`, and at least one canonical `session-<ID>.md` file. If the directory is missing or unreadable, print an error and stop — this skill repairs an existing split plan; it does not create one.

Record the optional `--cwd`, `--harness`, `--commit-per-session` / `--commit-at-end`, `--state-dir`, and `--max-pending-sessions` values. They will be forwarded verbatim to every `asl preflight` invocation so that the same set of checks runs on every iteration.

Take `--cwd` from preflight's `workspace_root` when the payload reports one. An
existing binding mismatch is not an invocation typo that this skill may paper
over; surface the atomic `asl prepare PLAN_DIR --resume --cwd NEW_WORKSPACE
--rebind-workspace` remediation instead.

### Step 2: Baseline Preflight Run

Run the baseline preflight using the Bash tool:

```text
asl preflight <plan-dir> --json [--cwd <root>] [--harness <name>] [--commit-per-session|--commit-at-end] [--state-dir <dir>] [--max-pending-sessions <n>]
```

Capture stdout. Parse the JSON body. Expect the stable shape emitted by `agent_session_loop.preflight_output._preflight_payload_fields`:

- `ok` (bool) — `True` only when every finding is green
- `findings` (array) — each item has `severity`, `category`, `message`, optional `session_id`/`path`/`line`/`detail`
- `findings_by_severity` (counts: `red`, `yellow`, `green`)
- `repair_hints` (array) — one entry per finding in the same order, each with `category`, `check_id`, `severity_hint`, `message`, `question_template`, `fix_category`
- `readiness` (object | null), `expected_readiness_sha256` (string | null)
- `max_pending_sessions` (int | null)
- `mark_loop_ready_requested` (bool), `marked_loop_ready` (bool)
- Registered plans add `workspace_root`, `registry_digest`, and ordered `repositories`; require them to match the manifest registry and keep their qualified root/origin/overlap findings intact.

If exit code is non-zero and the JSON body contains a `reason` of `plan-structure`, print the error and stop — the plan directory itself is malformed and must be repaired or recreated with `session-split` before this skill can help. A `reason` of `plan-not-found` means no directory exists at that path: print the error and the `plan-structure.missing` repair hint, and stop so the user can supply the right `<plan-dir>` (a typo or a moved plan), rather than recommending a re-split.

If `ok` is `True` and the baseline already has no red/yellow findings, skip directly to Step 4e (Run-History Pass), then Step 5 (Mark Loop-Ready). If the only red/yellow findings are `manifest-readiness` and/or `progress-journal-missing` findings, also skip to Step 4e, then Step 5: `asl preflight --mark-loop-ready` is the canonical repair for missing readiness metadata, stale readiness SHA, and `draft`/`reviewed` readiness state, **and** it auto-backfills stale/missing `progress.md` (force semantics) when `progress-journal-missing` is the only remaining non-readiness blocker. Both repairs surface in the JSON payload's `auto_repairs` array.

Print a one-line baseline summary (e.g., `Baseline: 3 red, 2 yellow, 8 green`) so the user can see the starting state.

### Step 3: Triage Findings and Pair With Hints

Build an in-memory list of `(finding, hint)` pairs by zipping `findings` and `repair_hints` index-for-index. Drop green findings — they are informational and never block.

Sort the surviving pairs to keep the user's attention on the most impactful items first:

1. Red severity before yellow.
2. Within each severity, group by `fix_category` in this priority order so related repairs cluster together:
   - `plan-recreate`, `plan-edit`, `manifest-update`, `filename-rename`, `session-recipe-edit`, `env-state`, `env-install`, `invocation-fix`, `informational`
3. Within each `fix_category`, preserve preflight's original finding order.

Aggregate counts per `fix_category` and print a short triage table before opening Q&A so the user knows the shape of the repair work:

```
Repair plan:
- plan-edit: 2 (sessions 3, 5)
- manifest-update: 1
- env-state: 1
```

Keep factual preflight corrections distinct from scope and design decisions. You may advise when verification does not exercise the claimed environment or integrations, broad gates repeat without a justified boundary, or integration is deferred too late; those are planning observations, not invented preflight failures. Do not silently weaken a contract or reduce scope to clear a finding.

### Step 4: Iterative Repair Rounds

Run up to **5 rounds** of guided repair. Each round handles a small batch (1–3 findings) and then reruns preflight.

#### 4a. Pick Up to 3 Findings for This Round

Take the next 1–3 unresolved `(finding, hint)` pairs from the sorted triage list. Prefer at most one pair per `fix_category` per round so the user can switch contexts smoothly. If only one finding remains in the batch, still proceed — the round will be short.

#### 4b. Render the Questions

For each picked pair, build an `AskUserQuestion` entry using the hint's `question_template`. Substitute `str.format` keys from the finding's fields (`session_id`, `path`, `line`, `detail`, `message`). If a key is missing on the finding, substitute the empty string rather than failing — the templates are tolerant by design.

Choose the option set based on `fix_category`:

- `plan-edit`
  Question header: short category label (≤12 chars). Options:
  - `Walk me through it` / "Open the file and apply guided edits with my answers"
  - `Suggest a draft` / "Generate a proposed edit I can review and tweak"
  - `Skip for now` / "Leave this finding unresolved this round"

- `manifest-update`
  - `Run mark-loop-ready` / "Re-run `asl preflight --mark-loop-ready` once non-readiness blockers are clear"
  - `Inspect blocker` / "Show why mark-loop-ready cannot safely refresh the derived readiness block yet"
  - `Skip for now` / "Leave this finding unresolved this round"

- `progress-journal-missing.backfill`
  - `Run backfill --force` / "Run `asl backfill-progress --force <plan-dir>` to rebuild `progress.md`, then rerun preflight and mark-loop-ready"
  - `Defer to mark-loop-ready` / "Skip the direct backfill; `asl preflight --mark-loop-ready` will auto-backfill in Step 5 when this is the only remaining non-readiness blocker"
  - `Skip for now` / "Leave this finding unresolved this round"

- `filename-rename`
  - `Apply the rename` / "Rename the file to the canonical name shown in the finding detail"
  - `Skip for now` / "Leave this finding unresolved this round"

- `session-recipe-edit`
  - `Edit the Verify recipe` / "Update the JSON Verify block in the session file"
  - `Skip for now` / "Leave this finding unresolved this round"

- `env-state`
  - `Run the suggested fix` / "Run `asl unlock`, stash dirty changes, etc."
  - `I'll fix it outside the skill` / "Pause this finding; I'll resolve it elsewhere"
  - `Skip for now` / "Leave this finding unresolved this round"

- `env-install`
  - `Show install instructions` / "Print the suggested install command and pause"
  - `Drop the dependent flag` / "Re-run preflight without `--commit-*` or harness flags"
  - `Skip for now` / "Leave this finding unresolved this round"

- `invocation-fix`
  - `Pick a different --cwd` / "Provide a new repo root and rerun preflight"
  - `Skip for now` / "Leave this finding unresolved this round"

- `plan-recreate`
  - `Stop and recreate the plan` / "Exit so I can rerun `session-split` from scratch"
  - `Skip for now` / "Leave this finding unresolved this round"

- `informational`
  - Do not ask a question; surface the message inline.

Open one `AskUserQuestion` call with all picked questions in the same batch.
Every question is blocking: do not set an auto-resolution timeout, choose a
recommended/default answer, or continue when the user has not answered.

#### 4c. Apply the User's Answers

Apply edits one finding at a time:

- **plan-edit**: Read the session file from `finding.path`. For missing/malformed `## Completion Contract` errors, build the contract scaffold using the parser shape (a `### Done when` bullet list and a fenced ```json``` Verify block whose `session` matches `session_id`). For a registered plan, every check needs a valid `repo` from the session read scope and every `path` / command `cwd` must remain relative beneath that repository; absolute paths and upward traversal are invalid. For a legacy plan, remove unsafe `..` traversal or keep an absolute path only when it resolves inside the bound root. For ambiguity sentinels or repository-ambiguous prose, jump to `finding.line` and use the user's wording or qualified `Alias:path` choice. After every edit, re-read the file to confirm the change landed.

- **repository-footprint**: When the payload's `auto_repair_plan` carries steps whose `category` is `repository-footprint`, they are the registry migration — drive them exactly as the `repository-registry-required` entry below describes. Otherwise the escape stays inside one Git repository and no registry row can describe it: print the payload's `repository_footprint.suggested_registry_table` and `suggested_scopes`, then stop with `PREFLIGHT_ITERATE_PAUSE: plan-recreate`. Registry rows are durable plan content, so this skill never writes them by hand; the migration ends in `asl prepare --resume --rebind-workspace`, which is outside this loop.

- **repository-registry-required**: Do not pause first — this finding is auto-repairable whenever the payload carries its two steps, which preflight emits only when the derivation the migration itself runs admits the plan. Print the payload's `repository_intent.git_roots`, then drive the two `auto_repair_plan` steps in listed order, at most one attempt each, using each step's authoritative `argv` array: `asl register-repositories <plan-dir> --cwd <bound-root> --json`, then `asl prepare <plan-dir> --resume --rebind-workspace --cwd <workspace-root>`. Re-run preflight with the same root afterwards. The command derives the top-level `## Repositories` table, the per-session `**Reads repositories**:` / `**Writes repositories**:` scopes, and a `repo` alias plus repository-relative `path`/`cwd` on every contract check from disk, so this skill still never writes an alias, an origin, or a scope ASL did not derive. Stop with `PREFLIGHT_ITERATE_PAUSE: plan-recreate` only when the migration answers `status: "refused"`, and name its `missing_fact` (`workspace-root`, `repository-origin`, `contract-path-outside-registry`, `command-check-repo`, or `completed-handoff-paths`) verbatim — a refusal writes zero bytes, and the named fact is the one thing a human has to supply. When the payload carries no registry steps at all (preflight ran without `--cwd`, the plan resolves into a single Git root, or the derivation already refuses — for a completed handoff still recording bare `Files modified` paths, an unobservable `origin`, or a contract check under no registered repository), emit the payload's `suggested_pause` verbatim instead; its detail names that `missing_fact` when there is one, so no step has to be run to discover it. Never answer this finding by supplying a different `--cwd`, and never narrow the plan to one checkout. `--mark-loop-ready` still refuses while the category is red; only the migration clears it.

- **manifest-update**: Defer the repair until Step 5 and use `asl preflight --mark-loop-ready`; never hand-edit readiness state, SHA, or timestamp. Registry rows are durable plan content rather than derived readiness metadata, so a registry correction requires an explicit user-approved plan edit followed by fresh preparation evidence.

- **progress-journal-missing.backfill**: When the user picked `Run backfill --force`, run `asl backfill-progress --force <plan-dir>` via Bash; the command rewrites `progress.md` atomically from completed handoffs. Confirm the file exists after the call. When the user picked `Defer to mark-loop-ready`, take no action this round — Step 5 will auto-backfill via `asl preflight --mark-loop-ready` when no non-readiness/non-progress blockers remain.

- **filename-rename**: Use Bash to `git mv` (preferred when the plan directory is tracked) or `mv` the source to the canonical target named in the finding `detail` (which is always formatted as `rename to <target>`). Never rename outside the plan directory.

- **session-recipe-edit**: Open the session file. The Verify recipe is a fenced ```json``` block inside `## Completion Contract`. Edit only that block: bump timeouts, fix `path` values, relax regex patterns — never silently delete a check. If the user picked `Skip for now`, leave the recipe alone.

- **env-state**: Execute only the preflight hint's non-forced repair. A stale lock may be cleared through ordinary `asl unlock <plan-dir> --json`; an active lock is a hard stop requiring the user to wait for or investigate the live runner, and this skill never uses `asl unlock --force`. For dirty worktrees, print `git status --short` for the affected legacy root or each affected registered alias and pause for the user to stash/commit outside the skill — do not stash on their behalf. Mark the finding as deferred if the user chose `I'll fix it outside the skill`.

- **env-install**: Print the suggested install hint from the hint `message` and pause. If the user picked `Drop the dependent flag`, drop the matching CLI flag from the in-memory invocation state so subsequent preflight runs do not re-trigger the finding.

- **invocation-fix**: Ask the user for a new `--cwd` value via a follow-up question, validate the path with Bash `test -d`, and update the in-memory invocation state only when it is the correct legacy repository root or matches the registered plan's durable workspace binding. A different registered workspace uses the explicit atomic rebind command instead. Do not edit metadata or other plan files to simulate a rebind.

- **plan-recreate**: Print a short message recommending `<skill-prefix>session-split <source-plan>` and stop the skill with `PREFLIGHT_ITERATE_PAUSE: plan-recreate` so the user can pick up outside this loop.

- **informational** or `Skip for now`: leave the finding alone but record it as "deferred" so it does not re-enter this round's batch.

When an edit is applied, print a one-line confirmation naming the file and the change (`Edited session-3.md: added Completion Contract scaffold`). Use the same phrasing the final report will repeat.

#### 4d. Rerun Preflight and Re-Triage

After processing the round's batch, rerun `asl preflight <plan-dir> --json` with the same forwarded flags. Parse the fresh JSON.

Compare `findings_by_severity` against the previous report:

- If red+yellow strictly decreased: continue to the next round with the remaining unresolved findings, unless only `manifest-readiness` and/or `progress-journal-missing` findings remain; in that case proceed to Step 4e, then Step 5 (both are auto-repaired by `asl preflight --mark-loop-ready`).
- If red+yellow stayed the same or increased: surface the diff to the user. Ask whether to retry the same batch with different answers, skip to the next finding, or stop. Do not silently loop on findings that are not improving.
- If red+yellow reached zero: proceed to Step 4e, then Step 5.

Always rebuild the `(finding, hint)` pairs from the fresh report. Hint identity may change (for example, `manifest-readiness.sha-mismatch` may become `manifest-readiness.state-not-loop-ready` after an edit) and stale pairs must not drive a new question.

If five rounds complete without reaching green, stop the loop. Step 5 will refuse to mark loop-ready and Step 6 will report what is left.

### Step 4e: Run-History Pass

Run this once, on every path into Step 5 (including the Step 2 shortcuts), before marking loop-ready: an edit after the mark would make the readiness SHA stale again.

```text
asl retro check <plan-dir> --json [--cwd <root>] [--state-dir <dir>]
```

It matches what earlier runs tripped on against this plan's pending sessions; it never blocks readiness, so treat it as evidence for edits, not as findings to drive to zero.

- Every `timeout_risks` entry is a fact: the check's `timeout_seconds` is below the longest run the same command needed before. Raise it in the session file to the suggested value in its `advice` without asking; list it among the edits.
- For `matches`, take at most 3, `warning` tier first, and ask one AskUserQuestion round (header `Run history`, `multiSelect: false` per question). Name the pattern's `title`, the `sessions` it hits and its `evidence` in the question, and offer:
  - `Apply advice` / the pattern's first `advice` line, applied as a session-file edit (instructions or Verify recipe)
  - `Keep as is` / "Leave the plan unchanged this time"
  - `Dismiss pattern` / "Run `asl retro dismiss <pattern_id>`; it stops being reported"
  - `Accept pattern` (only for a `candidate`) / "Run `asl retro accept <pattern_id>`; later checks report it as a warning", combined with `Apply advice`
- Run `asl retro accept` or `asl retro dismiss` only when the user picked that option; the decision is theirs. Pass `--note` with their reason when they gave one.
- After any edit, rerun `asl preflight <plan-dir> --json` with the forwarded flags and return to Step 4 if it found something new.
- Degrade silently: when `asl retro check` is unavailable or fails, skip this step and say so in one line of the final report.

### Step 5: Mark Loop-Ready

When the most recent preflight returns `ok: true`, or when its only remaining red/yellow findings are `manifest-readiness` and/or `progress-journal-missing` findings, run:

```text
asl preflight <plan-dir> --json --mark-loop-ready [--cwd <root>] [--harness <name>] [--commit-per-session|--commit-at-end] [--state-dir <dir>] [--max-pending-sessions <n>]
```

Forward the same flags that the iteration used so the readiness check sees the same environment. `--mark-loop-ready` auto-backfills `progress.md` (force semantics) when the only non-readiness blockers are `progress-journal-missing` findings; any such repair appears in the JSON payload's `auto_repairs` array with `action: "rewrite"` and `category: "progress-journal-missing"`. Parse the response:

- Success path: the JSON `reason` is `loop-ready-marked`, `marked_loop_ready` is `true`, `ok` is `true`, and `readiness.state` is `loop-ready`. Report success. If `auto_repairs` is non-empty, mention which categories were auto-repaired in the per-edit confirmation list.
- Refusal path: `reason` is `loop-ready-refused` and `mark_error` describes why. This is rare here because Step 4 should have driven the report to green; if it happens, treat it as a regression — rerun a single Step 4 round on the new findings, then retry the mark.
- Write-failure path: `reason` is `loop-ready-write-failed`. Print the `mark_error` and stop without retrying — the manifest write itself failed.

Skip Step 5 entirely when the loop ended without reaching green. The final report will name the unresolved findings instead.

### Step 6: Final Report

Print a concise summary:

```
Plan preflight iteration complete.

Plan: <plan-dir>
Rounds: <N> of 5
Baseline: <R> red, <Y> yellow, <G> green
Final:    <R> red, <Y> yellow, <G> green
Edits applied:
- <file>: <one-line change>
- <file>: <one-line change>

Run history: <W> warning(s), <C> candidate(s); <applied>/<asked> applied, <timeouts> timeout(s) raised
Loop-ready: marked | not marked (<reason>)

Next step:
- If marked: `<skill-prefix>session-run <plan-dir>/`
- If unresolved findings remain: list them with the relevant `check_id` and `fix_category`, then suggest `<skill-prefix>plan-preflight-iterate <plan-dir>` to resume in a fresh conversation
```

Do not re-print every preflight finding; the per-round confirmations already named the changes. Keep the report to one screen.

## Important Notes

- This skill only repairs an existing split plan. It never creates a plan, runs sessions, or invokes the harness directly. The runner contract (`asl run`) hard-gates on `loop-ready`, but it now self-heals stale/missing `progress.md` and recomputable `manifest.md` readiness metadata before pausing (surfaced via `readiness_gate_repair` in the run JSON); this skill is still the canonical interactive path for plan-edit, contract, env, and other non-derived blockers.
- The `repair_hints` array is the source of truth for what each finding means and how to fix it. Do not invent question wording from `finding.message` alone — use the hint's `question_template` so the UX is consistent with the preflight package's stable surface.
- Never modify a session file outside its `<plan-dir>`. Never modify the source plan referenced by `manifest.md`'s `**Split from**` line.
- `manifest.md` and `context.md` readiness rows and status tables are derived bookkeeping. The session-file handoffs remain the source of truth for completion. This skill must not change handoff statuses; it only repairs structure and metadata so the runner can start.
- When a finding's `fix_category` is `plan-recreate`, do not attempt repairs — stop the skill and recommend rerunning `session-split`.
- When a finding's `fix_category` is `env-install` or `invocation-fix`, the right action is to update the invocation, not the plan. Do not edit plan files to paper over an environment problem.
- In registered mode, preserve the ordered registry, exact session read/write scopes, repository-attributed checks, and qualified `Alias:path` handoff rules. Do not silence root/origin/overlap/scope findings by converting the plan to legacy syntax or selecting one child as `--cwd`.
- `repository-footprint` and `repository-registry-required` are non-bypassable: `--allow-not-loop-ready` does not waive them and `--mark-loop-ready` refuses while either is red. They are still repairable — `auto_repair_plan` carries the `asl register-repositories` migration and its rebind whenever the derivation that migration runs admits the plan — but never by choosing a root, narrowing the plan to one checkout, or writing a registry row ASL did not derive. Preserve the finding across rounds when the plan carries no steps for it.
- Always rerun `asl preflight --json` after a batch of edits. Trust the fresh JSON over remembered findings — overrides like `manifest-readiness.sha-mismatch` may resolve into different `check_id`s after an edit.
- Cap the loop at 5 rounds. If the plan is not green by then, stop and surface what is left; the user can re-invoke the skill after addressing structural issues by hand.
- Only mark loop-ready through `asl preflight --mark-loop-ready`. Do not write `**Readiness**` lines directly — the package is the only place that computes the canonical `Readiness SHA-256`.
- If `asl preflight --json` is unavailable (missing CLI, wrong version), stop with a clear error pointing at the install of `agent-session-loop`. Do not fall back to parsing text output.
