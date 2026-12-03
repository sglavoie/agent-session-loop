# Recipes that can fail: `asl contract-teeth`

A completion contract's `Verify` recipe is the runner's proof that a session
did its work. That proof is only as good as the recipe's ability to fail: a
recipe made of `just lint` and a test suite the session never touched passes
whether or not the session did anything. `asl verify` cannot tell the
difference, because it only ever runs the recipe against the finished tree.

`asl contract-teeth` runs the recipe twice, in fresh scratch worktrees, so the
operator's checkout is never touched:

1. **after**: at the revision the session finished on;
2. **before**: at the revision the session started from, that is, with the
   session's commits taken away.

```bash
asl contract-teeth PLAN_DIR [--session ID] [--cwd ROOT] [--base REV|ALIAS=REV ...] [--after REV|ALIAS=REV ...] [--keep-worktrees] [--state-dir DIR] [--json]
```

It never starts a model and never writes the plan or the state corpus. It
refuses with `reason: run-active` while a run holds the plan's lock: that run's
write guard watches linked worktrees, so the scratch checkouts would show up
as its own work.

## Verdicts

| Verdict | after | before | Meaning |
| --- | --- | --- | --- |
| `bites` | pass | fail | The recipe catches the session's work being absent. |
| `toothless` | pass | pass | The recipe would have passed had the session done nothing; add a check only the finished work satisfies. |
| `inconclusive` | fail | not run | The recipe does not pass on a clean checkout of the session's own result, so failing before it proves nothing. |

Each gate is also labelled: `bites` (passes after, fails before), `blunt`
(passes on both sides) or `unproven` (fails after). A `blunt` gate is normal
for lint- or suite-style checks; only the recipe as a whole is judged, so one
biting gate is enough. Conditional diagnostics (`on_failure_of`) never gate and
are not compared.

Exit status is 0 only when every checked recipe bites. Under `--json`, a run
where every recipe bites is `ok: true, reason: bites`; otherwise `ok: false`
with `reason` set to the worst verdict (`toothless` outranks `inconclusive`).
Either way the payload carries `verdict`, `counts` per verdict, one `sessions`
entry per checked session (its `ranges`, `gates`, `biting_gates`, `notes`,
`after_passed` and `before_passed`) and `skipped`.

## Where the revisions come from

The plan's event journal records every HEAD move a session made: each
`turn_finished` event's write-guard evidence compares every registered
checkout's `HEAD` before and after the turn (commits the worker made itself),
and each `commit_finished` event records a commit the runner made for the
session. For each session, the most recent run that moved a `HEAD` for it
supplies the range: the first move's `head_before` and the last move's
`head_after`, per repository, so a session reopened and run again is judged by
its latest attempt. Failed commits and linked-worktree checkouts are ignored.
A session that committed nothing (a review session, say) has no range. A registered repository the session did not commit in
is checked out at its current `HEAD` on both sides (`unchanged`).

`--base` and `--after` override either side; they need `--session`. A legacy
plan takes a bare revision, a registered plan one `ALIAS=REV` per repository.
Every range entry reports where its revisions came from: `recorded`,
`explicit` or `unchanged`.

Without `--session`, every session is considered: one with no
`## Completion Contract` (`no-contract`) or no recorded range
(`no-recorded-range`) is listed under `skipped` rather than failing the sweep,
so the command can run straight after `asl run` finishes. With `--session`,
those are errors, as are `empty-range` (before and after are the same
revision), `invalid-revision`, `invalid-session` and `cwd-error` (for a legacy
plan, `--cwd` must be inside a Git checkout).

## Scratch worktrees

Both sides are detached `git worktree`s under one temporary directory; a
registered plan's workspace is rebuilt there at each repository's registry
path, so checks resolve exactly as they do in the real workspace. The
worktrees are removed again (`git worktree remove`, then `git worktree prune`)
however the command ends, unless `--keep-worktrees` asks to keep them; the
session's `scratch_dir` then names where they are.

A fresh worktree holds only tracked files. A gate that depends on untracked
setup (a virtualenv, `node_modules`, build output) therefore fails on the
after side too and the recipe is reported `inconclusive`, not `bites`. Make
such a gate create what it needs, or judge that session by hand.
