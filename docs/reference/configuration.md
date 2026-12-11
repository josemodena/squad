# Configuration

Project settings are YAML-style front matter in `.codex/squad.local.md` or
`.claude/squad.local.md`. Run the init skill to create them from the packaged
template. The parser accepts scalar values and simple lists, not arbitrary YAML.
It never needs secrets in this file.

| Setting | Purpose |
| --- | --- |
| `repository` | GitHub `owner/name` |
| `project_owner`, `project_owner_type`, `project_number` | Project v2 identity; owner type `user` or `organization` |
| `origin_remote`, `mirror_remote`, `ssh_key` | Expected Git origin, optional mirror and optional SSH-key path |
| `scratch_root` | Unique durable worktree/runtime directory per project |
| `worktree_root` | Optional; where `gitw.sh start` creates each piece's worktree. Default `<scratch_root>/worktrees` |
| `project_manager_effort` | Main PM reasoning effort; default `high` |
| `engineer_effort`, `engineering_reviewer_effort` | Codex Sol roles are forced to `medium`; conflicting older values are ignored |
| `project_manager_model`, `architect_model`, `engineer_model` | Authoring/planning role assignments |
| `architecture_reviewer_model`, `engineering_reviewer_model` | Separate reviewer assignments |
| `max_workers` | Maximum claimed jobs; default 3, bounded by harness capacity |
| `job_runtime` | `off` (Claude Code default): Status on the board is the state; claims, checkpoints, Stage, Responsible role and `metrics` are retired. `on` (Codex default, which its conductor needs) keeps them |
| `continuation_mode` | `native`; `legacy` exists for migration only |
| `quota_mode` | `pacing`, `weekly`, or `unrestricted` |
| `quota_daily_percent`, `quota_weekly_cap_percent` | Voluntary allocation policy, not provider entitlement |
| `quota_command` | Executable producing the reading used by dispatch |
| `sprint_day`, `sprint_hour_utc` | Planning/reset convention |
| `tracks`, `owners`, `statuses` | Existing tracking categories/options |
| `decider`, `decider_label` | Human decision owner and decision-only work label |
| `conductor_session`, `conductor_command` | Harness-specific external recovery settings |
| `conductor_tab` | Claude Code: the zellij tab of the work (or single) session, which the conductor watches; default `lead` (older projects: the slug of `chief_of_staff` when that setting is present) |
| `conductor_wake`, `conductor_wake_after_minutes`, `conductor_wake_after_reset_minutes`, `conductor_wake_limit_repeats`, `conductor_wake_message`, `conductor_background_grace_minutes`, `conductor_alert_command` | Claude Code: waking an idle session (defaults `on`, `[15, 30, 60, 120]`, `2`, `3`, the plugin's text, `45`, none; an alert command may run 30 seconds at most, and the push helper's delivery is unproven, so prefer the guide's tracker-comment example); see [the Claude Code guide](../guides/claude-code.md#wake-an-idle-session) |
| `pm_sessions` | Claude Code: `two` opens a work session in `conductor_tab` and a management session, the one the Decider talks to, in `management_tab`; `one` opens the Project Manager alone in `conductor_tab`, through the same launcher. Default `two`; a settings file without the line gets two conversations, and `squad start` prints a NOTE saying so at every start until the line is written, so write `pm_sessions: one` to keep one. The relay between the two conversations passed the end-to-end check on the default Project Manager model and failed on the smallest model: if `project_manager_model` is a small model, keep `pm_sessions: one`. Each role keeps a record in `<runtime>/pm/`; see [the launcher](#the-project-manager-launcher) and [talking to the Project Manager](../guides/conversations.md). Ignored for Codex |
| `management_tab` | Claude Code, `pm_sessions: two`: the management session's tab; default `board` |
| `pm_remote_control`, `pm_push` | Claude Code: `on` (default) or `off`. With `on`, the management session starts with `--remote-control NAME` and its settings file turns push notifications on (`agentPushNotifEnabled`), as before; the work and single sessions are left to your own Claude Code settings. With `off`, no session gets `--remote-control`, and every launched session's flag settings say `remoteControlAtStartup: false` (for `pm_remote_control`) or `agentPushNotifEnabled: false` (for `pm_push`), which beat your own settings, so a Remote Control at startup you turned on for every session stays off here; push off also drops `PushNotification` from the management allow-list, and the management session then posts its alerts with `squad alert`. Managed settings still win. Any other value is refused by `squad start` and flagged by `squad doctor`. `squad status` shows each role's state; the end-to-end check always runs with both `off` |
| `pm_connectors` | Claude Code: `on` (default), `work-off` or `off`. With `on`, launched sessions load the claude.ai connectors on your account, as before. With `work-off`, the work session (or the single session, with `pm_sessions: one`) starts with `disableClaudeAiConnectors: true` in its flag settings and `ENABLE_CLAUDEAI_MCP_SERVERS=false` in its environment, both of which Claude Code documents as turning the claude.ai connectors off; the flag setting wins even when a settings file's `env` block names the variable, and its subagents run without them too. With `off`, the management session starts the same way too, and so does a conversation opened with `meeting.sh start pm`. Only the launched session gets them: nothing is written to a settings file other sessions read, so your other Claude Code sessions keep their connectors. `squad status` shows what Squad asked for: with `on`, or for the management session under `work-off`, a session still starts without connectors if your own environment or settings turn them off. MCP servers you configured yourself still load. Any other value is refused by `squad start` and `meeting.sh start pm`, and flagged by `squad doctor`; `squad status` shows each role's state; the end-to-end check always runs with `off` |
| `status_time`, `quiet_days` | Claude Code, `pm_sessions: two`: the work session's end-of-turn hook asks for today's STATUS on working days (Monday to Friday, local time) after `status_time`, once a day, unless one was added to the relay; and for a one-line STATUS when nothing for the Decider went to the relay for `quiet_days` working days. Defaults `17:30` and `2`; `board_status_time` and `board_quiet_days`, their 0.9.x names, are read for this release when these are unset. The two asks keep separate marks, so a morning quiet-days ask does not stop that evening's STATUS ask |
| `alert_public_repository` | Claude Code: `squad alert` refuses to post when the tracker repository is public (or its visibility cannot be read), because the comment would be public; `allow` posts anyway. Default unset |
| `management_name`, `work_name` | Claude Code: the names the two sessions answer to; defaults `<folder>-<hash4>-board` and `<folder>-<hash4>-work`, where the folder name is cut to 30 characters of `[A-Za-z0-9_-]` and `hash4` is the first four hex characters of the SHA-256 of the project's absolute path |
| `management_permission_mode` | Claude Code: the management session's `--permission-mode`; default `default`. Its own settings file allows exactly what an unattended turn needs |
| `work_permission_mode` | Claude Code: the work (or single) session's `--permission-mode`; default unset, your own default mode. When unset and no managed, project or local settings name a mode, the launcher names your own default mode in the session's flag settings; `squad status` shows each session's mode and where it came from. `bypassPermissions` needs the bypass prompt accepted once: `squad start` says how |
| `transcripts_dir`, `memory_store` | Optional housekeeping report inputs |
| `harness_changelog_url`, `harness_version_file`, `harness_watchlist` | Optional harness-release review |

Use the actual origin URL (SSH or HTTPS). Models must be available in the selected
harness/account. Values shown in the README are assignments, not an availability
guarantee. Selecting a skill does not itself change the session model.

Persist temporary quota policy with `squad policy --mode ... --reason ...`, rather
than relying on a comment in a handover. Runtime policy and pause are shared by
both harnesses if they use the same scratch root. `SQUAD_RUNTIME_DIR` overrides the
runtime location; otherwise it is `<scratch_root>/runtime`.

## Project fields

The initializer creates/retains Status, Track, Owner, Estimate (credits %), Sprint,
Iteration and Needed by, and adds Responsible role, Stage, Agreement, Design,
Priority, Forecast finish and Estimate (hours). Existing fields are retained.

Roles belong in Responsible role; GitHub Assignees are real GitHub accounts.
Labels describe work type/component. GitHub native blocked-by relationships record
prerequisites. Forecast finish is a forecast; Needed by is a requirement, not a
rule that prevents early work. See [eligibility rules](runtime.md#planning-and-tracking).

## Claude usage data

`squad quota` reads a usage file, by default `~/.cache/claude-code/usage.json`;
`SQUAD_USAGE_FILE` overrides that location. This section is the one place its
shape is described.

Squad ships a collector for Claude Code: `plugins/claude-code/squad/scripts/usage-statusline`,
a status line command. Claude Code passes it, on standard input, the
documented status line fields `rate_limits.seven_day` and
`rate_limits.five_hour`, each with `used_percentage` (0 to 100) and
`resets_at` (Unix epoch seconds). It reads only those four values and writes
the file atomically on each status line update. Claude Code sends them only to
claude.ai subscribers, and only after a session's first reply; with no weekly
window in the input the collector writes nothing, so an old file goes stale
instead of looking fresh. Install it with a `statusLine` entry in
`~/.claude/settings.json` (`"type": "command"`, `"command": "python3
<checkout>/plugins/claude-code/squad/scripts/usage-statusline"`), or call it
with `--quiet` from a status line script of your own; see
[your first hour, step 4](../getting-started/first-hour.md#4-check-from-the-terminal-3-minutes).

The file's shape (illustrative values, not a usable live reading):

```json
{
  "captured_at": 1764950400,
  "seven_day": {"used_percentage": 41.2, "resets_at": 1765209600},
  "five_hour": {"used_percentage": 23.5, "resets_at": 1764961200},
  "provider_windows": [{"used_percentage": 23.5, "resets_at": 1764961200}]
}
```

`captured_at` and `seven_day` are required. Timestamps are Unix epoch seconds
in UTC. The weekly record is the primary allocation input. Any record in
`provider_windows` at 100% or more blocks work until its reset; the collector
puts the five-hour window there. `five_hour` gives the conductor the reset
time of a five-hour limit it has hit. A reading older than one hour, or one
whose weekly reset has passed, is `stale`. The collector only writes while a
Claude Code session updates its status line, so after a quiet spell the
reading goes stale until a session works again, and the conductor waits for
that too. Never write the file by hand or with made-up figures.

`usage_command` is an optional reporting integration (historically `claude-usage`),
not an included collector. A custom `quota_command` can replace the reader if it
honours the runtime's JSON verdict/headroom contract and actual provider limits.
A missing collector means Claude capacity-aware dispatch is not ready to run.

## Local data and backups

Settings can contain paths, project identities and operational decisions; keep
them local by default. Runtime checkpoints can contain source and untracked files.
Restrict their filesystem access, avoid publishing logs, and back up durable state
according to the project's needs. Never delete a state directory to clear a
blocked job without reconciling the worker and its processes first.

## Board backup storage

Optional `board_backup_dir` selects the private durable base directory. By default
this is `<scratch_root>/board-backups`. Squad appends the GitHub host and
`<owner>-<project number>` so projects have separate histories and locks. Multiple
local workers on the same board must use the same base. See
[board backup and restore](../guides/board-backup.md) for retention and API limits.

## The Project Manager's model and session

`project_manager_model` and `project_manager_effort` (default `high`) apply to
every Project Manager conversation, independently for each harness. On Claude
Code, `conductor_session` names the zellij session; `meeting_zellij_session`, its
older name, is still read when `conductor_session` is not set. On Codex,
`meeting_zellij_session` optionally selects an existing Zellij session; otherwise
the launcher uses `ZELLIJ_SESSION_NAME`. See
[talking to the Project Manager](../guides/conversations.md) and
[Squad on Codex](../guides/codex.md#setup).

`decider` names the user in readiness requests; `decider_label` remains configurable.
`metadata_repair_estimate` defaults to 0.5 weekly percentage points for a bounded PM repair headroom check. See [owned blockers](../guides/blockers.md).

## Authority, replies and learning

| Setting | Meaning |
| --- | --- |
| `authority_file` | Optional project delegation document path, loaded into role context |
| `decision_makers` | Comma-separated GitHub logins whose identity the PM verifies for decisions |
| `github_reply_observer` | `true` by default; `false` disables background reply observation |
| `github_reply_interval` | Minimum seconds between comment scans, default 300, minimum 60 |
| `knowledge_dir` | Private learning-store base; defaults to runtime `knowledge/`, namespaced by repository and Project |

These settings do not grant additional authority. See
[decisions and learning](../guides/decisions-and-learning.md).

## GitHub API efficiency

`github_cache_seconds` defaults to 60 (0–300). `github_state_dir` defaults to
`~/.local/state/squad/github`; `github_budget_key` defaults to `default`.
Projects sharing a credential must share the latter two settings. These values
contain no secrets. See [API usage and recovery](../guides/github-api.md) for
fresh-claim guarantees, measured usage and multi-project behaviour.

## The Project Manager launcher

Claude Code only. `squad start` reads `pm_sessions` and opens each role in its own
zellij tab with `claude -n NAME`, a fixed `--session-id` on first start and
`--resume ID` afterwards. The zellij session is `conductor_session` when the
settings file sets it; inside zellij with none set, the current session; otherwise
`claude`. A session listed but not running is brought back first.

Each role has one record, `<runtime>/pm/<role>.json` (schema 1): `schema, role
(management|work|single), launch_id, session_id, name, tab, tab_id, zellij_session,
project, pid, pid_started, status (launching|waiting|running|gave-up), reason,
started_at, hook_seen_at, messaging_socket, permission_mode, remote_control, push,
pm_remote_control, pm_push, pm_connectors, connectors, settings_file, role_file`, plus the launch's model, effort and prompt. A role is
live while the process the record names runs (`pid` and its `/proc` start time),
never because a tab has its name; its tab is looked up by `tab_id`.

- A live role in its tab is left alone and focused.
- A dead role whose own tab is still there (after a crash) gets that tab closed by
  id and reopened with `--resume`; a dead role with no tab is reopened. Its own tab
  is the one whose id the record holds. Only when `squad start` has just brought the
  zellij session back (restored tabs get new ids) is a tab of the role's name taken
  as its own.
- An unreadable record, two tabs of a role's name, a tab of the role's name that is
  not the record's own, a live role whose tab id was not recorded, or a live role
  whose tab is gone is refused; `squad start --repair` closes those tabs by id (or
  records the one tab of a live role), but refuses again while a live process
  elsewhere holds the role. It closes a tab it did not open only when every
  terminal pane in it has an activity record and every record shows its
  conversation ended; otherwise it names the tab and leaves it to you. If zellij prints no id for a new tab, the launcher looks
  it up by listing the tabs.
- A Project Manager from 0.9.1 (a `squad start` meeting tab, or one started by hand
  in `conductor_tab`) is refused with "Type /exit in tab T, then run squad start
  again". Once its process has ended (pid and start time), the next run closes the
  leftover tab and resumes that conversation as the work (or single) role. When no
  process can be tied to it (a 0.9.1 meeting, or a tab whose hooks recorded no
  harness process), the refusal adds that only `squad start --repair` closes it,
  and `--repair` does so only when the tab's activity records prove it ended. The
  leftover tab is not closed while its shell runs another program, nor, without
  `--repair`, when that shell is not known.
- A conversation that `squad start` did not start (one started by hand, with no
  role record) in a role's tab, `conductor_tab` or `management_tab`, is found by its
  activity record: any record in the tab's panes that has not provably ended (no
  SessionEnd, and its process not proven gone) and is not a live role's own
  counts, whether or not its process is known. A live role's own conversation is
  its session id, or a process that is the role's process or a child of it, so a
  new session id inside the same process (after /clear) stays the role's. With
  `pm_sessions: two`, an open conversation of this project with no role in a tab
  of any other name counts too. `squad start` then opens nothing and names every
  such tab in one message: type /exit in each and run `squad start` again; the
  conversation from the work (or single) tab carries on as that role, resumed (the
  adoption follows the conversation found), and the management session starts new.
  It never closes or types into such a conversation, `--repair` included. See
  [moving from one conversation to two](../guides/migration.md#move-from-one-conversation-to-two).
- The unsaved-work warning at a turn's end goes to the work (or single) session
  only. The management session the record names never gets it; when its record
  cannot be read, the session's role variable decides, so a work or single
  session never loses the warning.
- With `pm_sessions: two` the work tab opens first and the management tab last, so
  you land on management. In a folder Claude Code does not trust yet, the work tab
  waits up to 30 minutes for the management session to start (you answer the trust
  question there), then gives up with the reason in its record.
- `--background` never focuses and never attaches; it returns any attached client to
  the tab it was on. From a plain terminal, `squad start` attaches you to the zellij
  session; from another zellij session it says how to detach first.
- `squad start` releases a conductor hold that `squad stop` set and prints any other
  hold still in force.

The conductor with `pm_sessions: two` watches and wakes only the work session.
The work session is alive while its record's process runs; the conductor reads
that record, not a tab name, and takes the zellij session from it. A hold skips
everything, restores included. With the work session alive and the management
session's process gone, it reopens management in the background, resumed and with
no prompt, so the restore costs no turn; a management record with no conversation
to resume is left for `squad start`. With the work session dead, the usual start
gates (quota, hand-over) apply and the launcher reopens both roles with
`--background`; after a reboot it brings the zellij session back first. A launch
younger than five minutes is left to finish. A usage limit in the management
session schedules no wake: what was sent to it then stays unacked in the relay.
A management session closed on purpose comes back too: after `/exit` there, the
next tick reopens it. To keep it closed, run `squad stop`, which holds the
conductor until `squad start`. With no `conductor_session` in the file, the
restore and the start open in the zellij session the records name.

### Hooks and the relay

- SessionStart (start, resume, clear, compaction) prints one line for a launched
  role: its role and name, the other session's name, the briefing path, the relay
  items not yet acked that are addressed to it and, for management, its questions
  still unanswered with their age. Only the exact launch and session id the record
  holds get it; a session that inherited the variables is an ordinary session.
- A session started by hand with `pm_sessions: two` in a role's tab (interactive
  only) gets the whole role text and a line saying it was started by hand: messages
  may be held and dropped, Remote Control is off, run `squad start`. With two
  sessions nothing renames a tab. With `one`, a session still names its tab
  `conductor_tab`, but only its own tab, by id, never the focused one; session end
  resets that tab the same way.
- The management session's prompts carry the relay items waiting for it and its
  open questions, until acked, and tell it to run `squad relay seen ID` before
  writing: the first check of an id answers `new` (exit 0) and every later one, or
  any check of an acked id, answers `seen` (exit 3), so a resend never reaches the
  Decider twice. The check is recorded under the relay lock.
- The work session's turn end is blocked once, never while it is already
  continuing for a Stop hook, with every ask that is due: resend items for
  management not acked 30 minutes after the last send or ask, at most twice per
  item; once both resends of a DECISION or WARNING are used and 30 minutes more
  have passed without an ack, `squad alert` with its first line, once; answer each
  new question from management, once; today's STATUS or the quiet-days line; and a
  briefing whose `as of` line is missing or over two hours
  old, at most once per two hours. Its time is UTC, from `date -u`. The hook works
  out every ask first and writes its marks and counters only after the reply is
  built; an ask whose mark cannot be written is left out.
- `squad relay add --kind status` writes `status-sent-<local date>`; the hook
  writes `status-asked-<local date>` or `quiet-asked-<local date>` for the ask it
  makes, and `briefing-asked`. Fields the hook adds to a relay item: `resend_asks`,
  `resend_asked_at`, `alert_asked_at`, `question_asked_at`; `squad relay seen` adds
  `seen_at`.
- An append that finds the file's last line cut off before its newline (a crash or
  a full disk) ends that line first, and an id in a cut-off line is never handed
  out again.

The files beside the records, for the slices that follow: `management.md` and
`work.md` (the rendered role texts, passed with `--append-system-prompt-file`),
`management-settings.json`, `briefing.md`, `relay.jsonl` (one JSON object per
line, `{id, to, kind, text, added_at, sends, last_sent_at, result, acked_at}`;
later lines for the same id override earlier ones; lock `relay.lock`), and the
stamps `status-sent-<date>`, `status-asked-<date>`, `quiet-asked-<date>`, `meeting-open` and
`adopt.json`.
