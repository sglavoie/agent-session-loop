# ASL Autopilot: quota resets and hung workers

On-demand reference for the `asl` skill (`../SKILL.md`): sleeping through a
provider quota reset, and handling `ACTION hang=<session>` or a
`reason: worker_hung` stop.

## Optional: sleep through a quota reset

A `quota-exhausted` pause is fail-closed by default — the helper stops
`user_required` and waits for a human. Pass `--wait-quota-reset` to the
**helper** (not inside the `--command` string) to let it sleep to the
provider's reset instead:

```text
<skill-dir>/scripts/asl-autopilot.py --command '<exact asl run command>' --supervision-id <launch-identity> --json --detach --wait-quota-reset
```

It waits only when every guard passes: the pause is `quota-exhausted`, the
runner parsed a reset hint (`retry_at` — a `Retry-After` second count, an ISO
timestamp, `N hours` / `N minutes`, or a time of day with an optional
`(Area/City)` zone; one naming an instant off the end of the calendar counts as
unparsed), the resulting wait fits an eight-day ceiling, and fewer than eight
resets have already been slept through in this supervision. It then
sleeps to that reset plus a five-minute buffer — in short slices measured
against the wall clock, so a machine suspend is noticed rather than slept out —
and relaunches the same plan through the ordinary chunk machinery. A reset
already in the past waits just the buffer, and each attempt spends one of the
eight resumes, so a provider that keeps rejecting converges to `user_required`
rather than looping. `auth-failed` and `invalid-model` never wait. Any declined
guard keeps today's `user_required` stop and names the guard under
`quota_wait.skipped`, so a run that could have waited always says why it did
not.

## ACTION hang=<session>

A helper launched with `--detach` keeps supervising through a suspected hang,
and `asl outbox supervise` reports the suspicion instead. Most of these turns
are only waiting on a long command and finish by themselves, so nothing has
stopped: the run, the helper and the loop all go on.

1. Tell the user in one or two sentences: the session, how long it has printed
   nothing, and what the worker's latest notice says it is waiting for.
2. Reissue the identical supervise command. Each hang is reported once, then
   again every 30 minutes while it lasts.
3. If the user wants it ended, follow the numbered steps under
   `reason: worker_hung` below, reading the evidence from
   `active_turn.hang_suspected` in `asl status <plan-dir> --json`. The helper is
   still attached, so skip the last step.

## reason: worker_hung

This stop is for a helper launched without `--detach`, or with `--no-mailbox`,
where nothing else would report the hang.


Two hard hang bars sit above the soft `WARN possibly stalled` line: the
runner's `result_received_process_alive` suspicion observed on consecutive
probes, or a probe whose idle time reaches the idle ceiling (classed
`zero_cpu_idle` when the runner's suspicion says so, else
`idle_ceiling_exceeded`). Both rest on the runner's process-tree CPU sampling,
accumulated per process identity so a descendant exiting between two samples is
not read as the tree going idle:
it raises neither suspicion class while the tree is burning CPU, and the idle
ceiling stands down whenever the live `hang_cpu_progress` sample reports
`progressing: true` — a worker piping through a buffering consumer is silent,
not stalled. An unknown sample (no fresh `ps`) still escalates.
When either bar fires, the helper stops with `reason: worker_hung`
without killing or waiting on the `asl run` child. Before the helper can reach
that unresolved stop, the runner gives only `result_received_process_alive` one
automatic recovery attempt: it re-samples the tree, requires the harness root
and each deepest leaf to retain the same pid, birth time, command, and ancestry,
then sends SIGTERM once to the verified leaves. It never escalates to SIGKILL,
never targets parent shells, and never does this for generic `zero_cpu_idle`, a
progressing or failed sample, or when process sweeping is disabled. A
root-only tree after a result (no descendants left) gets the separate
`verified_root_shutdown` policy instead: a Claude root still holding stdin has
it released first, then the identity-verified root gets SIGTERM and, only if
it is still the same process with no new descendants after a 30-second grace,
one SIGKILL. Resumed output clears the episode and the same runner continues.
`worker_hung` means that recovery was inapplicable or did not resume the turn;
the supervised child stays alive and keeps the plan lock. Its terminal
`supervision-end` record therefore marks the end of supervision only: that live
child can still publish mailbox questions and notices after the record lands.

Read `result.hang` first. It carries the `class`, the runner's `hang_suspected`
block verbatim (including its sampled `process_tree` and additive `recovery`
report), `idle_seconds`, `probes`, the plan/state/events paths, and the active
turn's artifact paths. The recovery report names its policy, attempt time,
signal, candidate/signaled/already-gone pids, identity mismatches, and signal
failures. Automatically recovered episodes have a later `turn_hang_cleared`
event and never reach this stop; a report inside `worker_hung` is an unresolved
attempt, not permission for a stronger signal. `supervised_child_pid` and
`detached` appear only when the helper launched the chunk itself. Then:

1. **Re-verify before trusting the snapshot** — pids get reused, so match on
   pid, birth time, command, and ancestry: compare
   `ps -axo pid,ppid,state,time,lstart,command` against
   `hang.hang_suspected.process_tree`.
2. **Ask the user before any further signal.** The automatic boundary was
   SIGTERM-only; unresolved cases require explicit approval.
3. If approved, kill **only the identified leaf** — the deepest zero-CPU
   descendant (e.g. a `perl .../diff-so-fancy` pager wedged under the worker's
   `/bin/zsh -c`) — never the runner or the `asl run` process.
4. Re-run the same helper command to re-attach and continue supervision.
