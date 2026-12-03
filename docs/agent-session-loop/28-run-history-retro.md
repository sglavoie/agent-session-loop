# Run history: `asl retro`

Every run leaves evidence in the state corpus: which verification commands ran,
how long they took, whether they failed, and why a run paused or a turn was
rejected. `asl retro` mines that evidence for failures that keep coming back
and reports them as patterns a plan author can fix before the next run starts,
instead of as a pause during it. It never starts a model and never writes the
corpus.

```bash
asl retro [--family check|pause|rejection] [--all] [--since-days DAYS] [--state-dir DIR] [--json]
asl retro check PLAN [--cwd ROOT] [--all] [--since-days DAYS] [--state-dir DIR] [--json]
asl retro accept PATTERN_ID [--note TEXT] [--state-dir DIR] [--json]
asl retro dismiss PATTERN_ID [--note TEXT] [--state-dir DIR] [--json]
asl retro forget PATTERN_ID [--state-dir DIR] [--json]
```

The default history window is the last 90 days.

## Pattern families

- `check`: one verification command, identified by the working directory it
  ran in and its exact argv (as `verification_check_started` recorded them).
  It earns a pattern when it shows one of these signals:
  - `fails-often`: at least 3 failures in at least 4 runs, making up at least
    20% of them;
  - `slow`: a median run of 10 minutes or more over at least 3 runs;
  - `timed-out`: any `command-timeout` failure;
  - `repair-exhausted`: a `verify-failed` pause that spent its verification
    repair budget on this check.
- `pause`: a `run_paused` reason recurring at least 3 times across at least 2
  plans in one repository. A `not-loop-ready` pause is refined by each
  preflight repair hint it carried (`env-git.dirty-worktree`,
  `baseline-stale.refresh`, ...). `verify-failed` pauses are left to the
  `check` family.
- `rejection`: a `turn_rejected` guard reason other than `verify-failed`,
  with the same recurrence threshold.

A plan's repository is the directory its verification commands ran in most
often; a plan that never ran a command check charges its pauses to no
repository, so those patterns appear in `asl retro` but match no plan.

Each pattern carries a stable `id` (family plus a digest of its key, so the
same corpus fact keeps its id across scans), its `evidence` counts and
timestamps, up to five example runs, and `advice`: the plan change that would
have avoided it.

A pattern is `active` while its evidence recurs and becomes `settled` once it
stops: a `check` pattern after its 3 most recent runs all passed (a check that
is only `slow` never settles), a `pause` or `rejection` pattern after 21 quiet
days. `asl retro` hides settled patterns unless `--all` is given.

## Checking a plan: `asl retro check`

`asl retro check PLAN` reads the completion contracts of the plan's pending
sessions, resolves every command check exactly as `asl verify` would (pass the
same `--cwd` as `asl prepare` and `asl run`), and reports:

- `check` patterns whose command the plan runs: `exact` when the cwd and argv
  are identical, `similar` when one argv is a prefix of the other (at least two
  words in common) in the same directory;
- `pause` and `rejection` patterns of the plan's repository (`match:
  repository`);
- `timeout_risks`: any command check whose `timeout_seconds` is below the
  longest run the same command needed before, with a suggested value (1.5x the
  longest run, rounded up to a minute, between 60 and 3600 seconds). These are
  facts about the plan, not patterns, and cannot be dismissed.

Every match has a `tier`: `warning` when the operator accepted the pattern,
`candidate` when no one has decided yet, and, only with `--all`, `settled` or
`dismissed`. `warning_count` counts accepted matches plus timeout risks;
`candidate_count` counts undecided matches. The command exits 0 whatever it
finds: its findings are advice, and the readiness gate does not read them.
A plan whose sessions are all complete matches nothing.

`asl prepare` runs the same check after a successful preparation and adds the
result to its output: a `retro` object in `--json` output (`check_command`,
`warning_count`, `candidate_count`, `titles`, or `error` when the corpus could
not be read), and a `Run history:` line before the run command in text output
when anything matched. Preparation never fails because of it.

## Decisions

`asl retro accept PATTERN_ID` marks a pattern as a real hazard, so `asl retro
check` reports it as a warning; `asl retro dismiss PATTERN_ID` marks it as
noise or as a cost knowingly paid, so it stops being reported; `asl retro
forget PATTERN_ID` clears either. `--note` records why. Accepting or dismissing
an id that no current pattern has is refused with reason `unknown-pattern`.
Decisions are the operator's: they live in `<state root>/retro/decisions.json`,
written atomically, and a symlink or special file in its place is refused.

## JSON

`asl retro --json` returns the common success envelope with `state_root`,
`since_days`, `window_start`, `generated_at`, `state_dirs_scanned`,
`state_dirs_active`, `checks_observed`, `pattern_count`, `patterns` (each with
`id`, `family`, `key`, `title`, `signals`, `status`, `repo`, `evidence`,
`advice`, `examples`, `decision` and `decision_note`), `hidden` (counts of
settled and dismissed patterns left out) and `decisions_path`.

`asl retro check --json` returns `plan_dir`, `root`, `sessions_considered`,
`command_checks`, `warning_count`, `candidate_count`, `matches` (each with
`tier`, `match`, `pattern_id`, `family`, `title`, `signals`, `status`,
`advice`, `evidence`, `decision_note`, `sessions` and the matched `checks`),
`timeout_risks` and `hidden`.

Errors use the common error envelope: `input-error` for a non-positive
`--since-days`, `decisions-error` for an unreadable or unsafe decisions file,
`unknown-pattern`, and the usual plan-resolution reasons (`ambiguous-plan`,
`plan-not-found`) for `retro check`.
