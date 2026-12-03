# ASL Autopilot: run history

On-demand reference for the launch and Step 4 of the `asl` skill
(`../SKILL.md`).

`asl retro` mines earlier runs for failures that keep coming back. Use it twice
per supervision: once before the first launch, and again when reporting.

## Before the first launch

Run it once before Step 1 (not on a `needs_agent_reply` resume), with the
command's own `--cwd`:

```text
asl retro check <plan-dir> --cwd <root> --json
```

It reports what earlier runs tripped on that applies to this plan's pending
sessions:

- `timeout_risks`: checks whose `timeout_seconds` is below the longest run the
  same command needed before, so they may time out in this run;
- `matches` with `family: check`: gates this plan runs that failed often, ran
  long or timed out before;
- `matches` with `family: pause` or `rejection`: stops that recurred in this
  repository, such as `not-loop-ready (env-git.dirty-worktree)` or
  `not-loop-ready (baseline-stale.refresh)`.

It never blocks: launch regardless. Then:

- Clear what you can verify without editing the plan. A dirty-worktree pattern
  means checking `git status` in the root before launching a commit-mode run
  and telling the user if the tree is dirty; a stale-baseline pattern means
  telling the user that `asl baseline <plan-dir>` refreshes it.
- Never edit a loop-ready plan to apply a pattern's advice: an edit makes the
  readiness SHA stale and the run refuses to start. Plan changes belong to
  `plan-preflight-iterate`, before the run.
- Keep the `warning` and `candidate` titles and their `pattern_id`s for the
  report.
- When the command fails or `asl retro` is missing, skip this silently.

## When reporting (Step 4)

When a pause, a verification failure or a hang matches a pattern reported
before launch, say so and cite its `pattern_id` and evidence: the recurrence is
the case for fixing the plan rather than retrying it. For a `candidate` that
fired again, hand the user `asl retro accept <pattern_id>` (and `asl retro
dismiss <pattern_id>` for one they judge to be noise). Accepting or dismissing
a pattern is the user's decision, never the supervisor's.
