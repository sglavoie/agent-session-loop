# Agent Session Loop

Agent Session Loop (`asl`) runs a split agent session plan one session at a
time: it prepares and preflights the plan, drives a coding-agent harness
(Codex, Claude, or Copilot) through each session, verifies and optionally
commits the result, and pauses with a structured reason whenever a human or a
supervising agent has to decide something. This file is the index of the full
reference; the [operator guide](asl-guide.md) is the shorter tour.

`agent-session-loop` repeatedly invokes an agent harness against a split
session plan directory. The default short executable alias is `asl`. Each
harness turn runs one `$session-run` or `/session-run` invocation, then the
runner re-reads the plan files before deciding whether to continue.

```bash
bin/.local/bin/asl run ~/.local/share/agent-plans/example-plan/ --harness codex
bin/.local/bin/asl run ~/.local/share/agent-plans/example-plan/ --harness codex --max-sessions 1
bin/.local/bin/asl run ~/.local/share/agent-plans/example-plan/ --harness codex --commit-per-session
bin/.local/bin/asl run ~/.local/share/agent-plans/example-plan/ --harness codex --commit-at-end
bin/.local/bin/asl run ~/.local/share/agent-plans/example-plan/ --harness codex --note "operator reference"
bin/.local/bin/asl run ~/.local/share/agent-plans/example-plan/ --harness codex --review-harness claude
bin/.local/bin/asl run ~/.local/share/agent-plans/example-plan/ --harness codex --dry-run
bin/.local/bin/asl status ~/.local/share/agent-plans/example-plan/
bin/.local/bin/asl tail ~/.local/share/agent-plans/example-plan/
bin/.local/bin/asl sessions
bin/.local/bin/asl sessions --running
bin/.local/bin/asl sessions --recent --limit 5
bin/.local/bin/asl sessions --json
```

The package is stdlib-only and lives in `agent_session_loop/`. The executable
wrapper at `bin/.local/bin/agent-session-loop` adds this repository to
`sys.path` and dispatches to the package CLI. `bin/.local/bin/asl` is a
relative symlink to that wrapper. The long executable remains available.

## Reference parts

The full reference is split into the files below, in reading order. Section anchors resolve within each file.

- [Setup](agent-session-loop/01-setup.md)
- [Commands](agent-session-loop/02-commands.md)
- [Live Mailbox and Future-Turn Model Control](agent-session-loop/03-live-mailbox-and-future-turn-model-control.md)
- [Live reply wait and fallback](agent-session-loop/04-live-reply-wait-and-fallback.md)
- [Command Behavior (continued)](agent-session-loop/05-command-behavior-continued.md)
- [Terminal success semantics](agent-session-loop/06-terminal-success-semantics.md)
- [Review repair cycles, preflight, and run controls](agent-session-loop/07-review-cycles-preflight-and-run-controls.md)
- [Redirect delivery and recovery](agent-session-loop/08-redirect-delivery-and-recovery.md)
- [Run-scoped guards](agent-session-loop/09-run-scoped-guards.md)
- [Repositories](agent-session-loop/10-repositories.md)
- [Plan preparation, metrics, replies, and the assurance ledger](agent-session-loop/11-prepare-metrics-replies-and-assurance.md)
- [Assurance in metrics, retention, and consumers](agent-session-loop/12-assurance-in-metrics-retention-and-consumers.md)
- [Harness Commands](agent-session-loop/13-harness-commands.md)
- [Safety Modes](agent-session-loop/14-safety-modes.md)
- [Conversation continuity](agent-session-loop/15-conversation-continuity.md)
- [JSON Output](agent-session-loop/16-json-output.md)
- [JSON Output (continued)](agent-session-loop/17-json-output-continued.md)
- [Pause Semantics](agent-session-loop/18-pause-semantics.md)
- [Autopilot Skill (`$asl`)](agent-session-loop/19-autopilot-skill-asl.md)
- [Troubleshooting](agent-session-loop/20-troubleshooting.md)
- [Operations and plan summaries](agent-session-loop/22-operations-and-plan-summaries.md)
- [Recovery card payload](agent-session-loop/23-recovery-card-payload.md)
- [Supervision Bridge](agent-session-loop/25-supervision-bridge.md)
- [Observational and mutation guarantees](agent-session-loop/26-observational-and-mutation-guarantees.md)
- [Redirect recovery before restarting](agent-session-loop/27-redirect-recovery-before-restarting.md)
- [Run history: `asl retro`](agent-session-loop/28-run-history-retro.md)
- [Recipes that can fail: `asl contract-teeth`](agent-session-loop/29-contract-teeth.md)
