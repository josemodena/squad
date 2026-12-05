# CLI reference

`squad` is a thin dispatcher to deterministic plugin scripts. It forwards arguments
as separate values, preserves exit status, and does not ask a model to perform
routine GitHub operations.

```text
squad [--harness codex|claude-code] [--project DIR] COMMAND [ARGS...]
```

Global options go **before** the command. The command walks parent directories to
find project settings. If both harnesses have settings, select one explicitly.
`SQUAD_HARNESS` and `SQUAD_PROJECT_DIR` provide the same selection through the
environment. `SQUAD_SETTINGS` selects a custom settings file; use `--harness` when
its location does not identify the harness.

| Command | Purpose |
| --- | --- |
| `squad start [planning\|retro\|delivery] [--dry-run]` | Open/focus the correctly configured main PM in Zellij |
| `squad start ... --background` | Claude Code: open what is missing without focusing a tab or attaching (for the conductor and automatic restores) |
| `squad start ... --repair` | Claude Code: close extra tabs of a role by id when the start was refused as ambiguous |
| `squad relay add --to management\|work --kind K --file F` (or `--text='TEXT'`, or `-- TEXT`) | Claude Code, two sessions: write a message to the relay before sending it; prints its id. `--text` needs no file, so the management session adds an item without a permission prompt. An empty text is refused |
| `squad relay sent ID --result delivered\|failed`, `squad relay seen ID` (before acting: `new`, exit 0, the first time; `seen`, exit 3, for a repeat), `squad relay ack ID`, `squad relay list [--to R] [--unacked] [--json]` | Claude Code: record a send, acknowledge after acting (for an item to the management session the line tells it to end the turn with `·` alone; a second ack is a duplicate and writes nothing), list items |
| `squad alert --text='TEXT' \| --file F [--issue N]` | Claude Code: post the alert text (inline, so no file is written, or from a file; `--text=` or `--` for text that starts with `-`; empty text is refused) as a comment on the running sprint issue (the management session's fallback when a push is not sent); refuses a public repository unless `alert_public_repository: allow` |
| `squad stop [--force]` | Claude Code: set the conductor hold, then close the Project Manager tabs by id, only those of a live record; refused while the work session runs a turn, has a background agent due or has no activity record, unless `--force`; refused even with `--force` while the management session runs a turn. A refused stop keeps the hold until `squad start`. The conversations stay resumable; `squad start` resumes them and releases that hold |
| `squad --help`, `squad --version` | Help/version without settings or authentication |
| `squad --harness codex doctor` | Read-only prerequisite checks; no agent calls |
| `squad doctor --offline` | Skip the GitHub authentication check. Claude Code also checks `claude` >= 2.1.236, that zellij `new-tab` takes a command, bypass acceptance for `work_permission_mode`, and with `pm_sessions: two`: no project, local or managed `crossSessionInbound: refuse`, distinct names, each role's record, and no conversation started by hand in a role's tab. A NOTE names any retired board chat setting the project still sets, and a 0.9.x status key read under its new name |
| `squad doctor --recovery` | Also check systemd and Go/Zellij prerequisites |
| `squad init check` | Inspect existing project provisioning |
| `squad init apply` | Create missing tracking/configured template resources |
| `squad init create-board "TITLE"` | Create a GitHub Project using configured ownership |
| `squad board [--fresh]` | Human-readable board with reported cache age |
| `squad status` / `squad recover` | JSON recovery summary and effective policy; Claude Code `status` also prints, on stderr, one line per Project Manager role: tab, name, live or dead, idle or busy, last turn, unacked relay items, Remote Control on or off, push on or off, permission mode and where it came from |
| `squad ready [--fresh]`, `squad next [--fresh]` | Shared board reads; current local ownership and quota checks |
| `squad fields ISSUE --file FILE` | One backed-up, verified group of field changes |
| `squad api-status` | Local request counters, budgets and cooldowns |
| `squad pm-claim JOB --issue N --worktree DIR --brief FILE` | Bounded PM diagnosis of stopped work |
| `squad inbox poll` / `inbox status` | Observe replies / inspect cadence and errors |
| `squad pm-check --session UUID` | Verify captured main PM identity before assuming the role |
| `squad context ROLE --issue N` | Role, authority and reviewed project records |
| `squad memory add` / `review` / `list` | Propose, review and inspect durable learning/decisions |
| `squad models` / `models --details` | Role/model assignments, optionally with required effort |
| `squad models --check-upgrades` | Read-only Codex upgrade suggestions and unfinished-job models |
| `squad quota --json` | Capacity reading; exit 0 run, 1 suspend, 2 stale, 3 missing |
| `squad pause --reason TEXT` | Block new work; does not kill running workers |
| `squad resume --reason TEXT` | Record an explicit resume; legacy holds remain |
| `squad policy` | Read effective voluntary policy |
| `squad metrics` | Measurements from recorded observations |
| `squad git COMMAND` | Existing branch/worktree/submit/review-gated merge helper |
| `squad handover ...` | Generate a structured handover |
| `squad session inspect\|attach\|rollover` | Codex managed-session operations |
| `squad conductor install --no-enable` | Install recovery without starting a new timer |
| `squad conductor uninstall` | Disable/remove the selected recovery adapter |
| `squad runtime --help` | Full typed runtime subcommand list |

The wrapper does not change existing command argument syntax. For example:

```bash
squad dependency add 42 17
squad field 42 "Needed by" 2026-11-01
squad field 42 "Responsible role" engineer
squad policy --mode unrestricted --reason "User waived voluntary pacing"
squad git submit "Add validated export" 42
```

The [runtime reference](runtime.md) documents claims, identities, checkpoints,
review evidence, external events and policy semantics. Older board/settings/Git
helpers print human-readable text; typed runtime commands return JSON. Do not
assume every command returns JSON.

`init` without arguments is `init check`, not an unattended configuration wizard.
Use the init skill for initial decisions. `doctor` does not alter settings, install
packages or prove model access. `session attach` starts a harness client; recovery
installation can start services unless you pass `--no-enable`.

The short command uses the local Squad checkout linked at installation time.
Inside an installed plugin, skills can use bundled scripts directly without the
short command. Keep checkout and installed plugin versions aligned.

## Board backup and restore

`board snapshot` saves a private, local Git-versioned export; `--dry-run` prints the
export only. `board restore FILE --dry-run` reports differences and blockers.
Apply requires `--apply --confirm PROJECT_NODE_ID --plan CONFIRMATION_HASH`; `--status-only` narrows scope.
See [storage, multi-project isolation and recovery limits](../guides/board-backup.md).

## Older meeting commands

`squad meeting start planning|retro` is an alias for `squad start`. On Claude
Code the other `meeting` subcommands (`status`, `checkpoint`, `complete`,
`reconcile`) act only on records of sessions started before the current
launcher. Inspect today's conversations with `squad status` and repair an ambiguous start
with `squad start --repair`; see
[talking to the Project Manager](../guides/conversations.md#start-stop-and-recover).

See [owned blockers and continuation](../guides/blockers.md) for `next`, `blocker`, `repair-claim`, claim assessments and mandatory handoffs.
