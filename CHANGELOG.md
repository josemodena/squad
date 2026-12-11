# Changelog

## 0.10.0 — 2026-12-11

0.9.0 and 0.9.1 were never tagged or published as releases. Their entries
below stay as they were written, and everything in them ships in 0.10.0, the
first release after 0.8.0.

Claude Code, two conversations by default:

- `pm_sessions` now defaults to `two`: `squad start` opens a work session and a
  management session, the one the Decider talks to. A settings file with no
  `pm_sessions` line gets two conversations at its next start; write
  `pm_sessions: one` to keep a single Project Manager. `/squad:init` writes
  `two` unless the Decider asks for one, and the conductor looks for the work
  session's record when the setting is left out. While the line is missing,
  `squad start` prints a NOTE at every start saying two is the default and how
  to keep one. The relay between the two conversations passed the end-to-end
  check on the default Project Manager model and failed on the smallest model:
  if `project_manager_model` is a small model, keep `pm_sessions: one`.
- The installation guide pins `v0.10.0`, and the 0.9.0 and 0.9.1 release notes
  no longer link to tags that do not exist.

Claude Code, sessions without the account's connectors:

- New setting `pm_connectors`: `on` (default, as before), `work-off` or `off`.
  With `work-off` the work session (or the single session) starts with
  `disableClaudeAiConnectors: true` in its flag settings and
  `ENABLE_CLAUDEAI_MCP_SERVERS=false` in its environment, so it and its
  subagents run without the claude.ai connectors on your account; with `off` the management session and a
  `meeting.sh start pm` conversation do too. It holds for every start: a first
  start, a replaced or resumed session, and the conductor's restart. Nothing is
  written to a shared settings file, so other sessions keep their connectors.
  `squad status` and `squad doctor` show it; another value is refused.
- Launched sessions, `meeting.sh start pm` included, no longer inherit the
  starting session's identity, bridge or messaging variables (`CLAUDE_CODE_SESSION_ID`, `CLAUDE_CODE_BRIDGE_*`,
  `CLAUDE_PID` and similar).
- The end-to-end run starts both sessions with `pm_connectors: off`, refuses to
  launch unless the dry run shows the switch for both, denies `PushNotification`
  and `RemoteTrigger` in its scratch projects, and checks the running processes'
  own environment.

Claude Code, the switch to two conversations:

- The unsaved-work warning at a turn's end goes to the work session only; the
  management session, which never changes files, no longer gets it. With one
  session nothing changes. A management record that cannot be read leaves the
  session's role variable to decide.
- `squad start` finds a live Project Manager conversation it did not start (one
  started by hand) in the work or the management tab, names every such tab in one
  message and opens nothing. It never closes or types into it, `--repair`
  included; before, `--repair` closed a hand-started management tab. After /exit
  the work tab's conversation carries on as the work session. The migration guide
  has the steps for moving from one conversation to two.
- Closing a tab fails closed. Any activity record in a role's tab that has not
  provably ended and is not a live role's own counts as someone else's, its process
  known or not (Claude Code run under another process name, say). `--repair`
  closes a tab it did not open only when every pane in it has a record and every
  record shows its conversation ended; a tab with no record (hooks older than
  0.8.0), or a 0.9.1 meeting whose process still runs, is named and left to you.
  Nothing closes until every role is decided, so a refusal leaves every tab as it
  was.
- The switch-over resumes the right conversation: the adoption is rewritten
  whenever it names another session than the one found, and a 0.9.1 meeting
  adoption is kept only until it has ended.
- With two sessions, an open conversation of this project in a tab of any other
  name is refused and named too: a Project Manager beside it would make two
  conversations working one board.
- A role's own live session stays its own after its session id changes in the
  same process (after /clear): its process, or a child of it, is the role's, so
  `pm_sessions: one` keeps its own live session as before.
- An adopted tab whose conversation has ended is not closed while its shell runs
  another program. `squad stop` closes only a live record's tab, never one a dead
  record names.
- The migration guide's step 2 lists what ends with /exit (background agents and
  shell tasks, wake-ups, loops and scheduled tasks made inside the conversation)
  and what carries over (relay items, the board); every `squad start` refusal
  points to it.
- No Squad command writes the settings file; the init skill, which does, now
  tells the person in one line that it changed and how to save it.

Claude Code, a usage reading without a script of your own:

- `scripts/usage-statusline`, a status line command, writes the usage file
  `squad quota` reads. It reads only the documented status line fields
  `rate_limits.seven_day` and `rate_limits.five_hour` (`used_percentage`,
  `resets_at`), writes `captured_at`, `seven_day`, `five_hour` and
  `provider_windows` atomically, prints a short `week N% | 5h N%` line, writes
  nothing when the input has no weekly window (so an old file goes stale
  rather than looking fresh) and always exits 0. `--quiet` lets a status line
  script of your own call it. Unit tests run it over sample inputs shaped as
  the documentation shows them and read the result with `claude-quota`. The
  reading still only moves while a session updates its status line.

Claude Code, the two conversations proved with real zellij and Claude Code
(`tests/e2e/two-sessions.sh`, opt-in, never in CI). What the fakes hid:

- On a machine whose own Claude Code settings name a default permission mode
  other than auto (bypass, say), Claude Code opened its one-time offer to make
  auto mode the default over the first screen of both launched sessions,
  because no other settings source named a mode. Each launched session now
  names the mode it starts in, in its own flag settings (`--settings`): the
  configured mode, or for the work and single sessions the user's own default
  when nothing is configured and no managed, project or local settings name a
  mode (those rank above the user's and still apply), so the session starts
  in the same mode as before. The user's settings are not changed, and are
  read from `CLAUDE_CONFIG_DIR` when it is set. `squad status` shows each
  session's mode and where it came from. The condition for the offer was read
  from Claude Code 2.1.337's behaviour and is not documented: recheck it after
  a Claude Code upgrade. The end-to-end run refuses to launch when a session
  would not name a mode the offer needs, never answers that offer (it stops
  with exit 3 on any dialog that mentions auto mode and a default, prints the
  results so far and says what to press in a session of your own), and never
  types into a screen that shows a dialog. It now reads idle a session at rest whose
  input box carries its `-n` name, and the relay check sends a DONE report of
  its own with `relay add --text`, so it no longer needs a working day's STATUS.
- The conductor could not wake a session started with `-n NAME`, which both
  launched roles are: Claude Code draws the name in the input box's top rule,
  and the screen reader took that for no input box. A labelled top rule now
  counts when its label is the session's own name, as the launcher recorded
  it; any other label (a build tool's banner, say) still is no input box, and
  the closing rule must still be plain.
- Claude Code drops a peer message identical to the sender's previous one, so
  an unchanged resend never arrived. The work Stop hook now asks for the ref
  line as `ref: <id> (resend N)`; the receiver dedupes by id as before. A later
  delivery notice that a message was dropped counts as a failed send.
- The management session ended its turn on the ack with no text, Claude Code
  asked it for visible output, and it wrote the STATUS twice. Its role now ends
  such a turn with `·`, and `squad relay ack` on an item to the management
  session says so in its one line: the message is written, end the turn with
  `·` alone, and write only `·` if asked for output.
- `squad relay add --text='TEXT'`: the management session runs in default
  permission mode, where writing a file for `--file` is a permission prompt.
  The role text asks for single quotes (double quotes would expand `$` and
  backticks). An empty text is refused; a text that starts with `-` goes as
  `--text=...` or after `--`.
- The daily STATUS ask names the first line, `FOR DECIDER: STATUS`; without it
  the work session put a bare "STATUS" text in the relay.
- A zellij session `squad start` creates no longer keeps zellij's empty shell
  tab beside the two conversations; the launcher waits for it to appear first.
  It closes that tab only when it can prove it: the session listing worked and
  lacked the session before this run created it, the session has that one tab
  beside the tabs this run opened, the tab holds one pane running the default
  shell with no command and not exited, and no role's record or tab name claims
  it, all read again just before the close. Otherwise nothing is closed.
- `squad stop` waits up to ten seconds for the closed conversations to exit, so
  a `squad status` straight after it no longer says they are live. A
  `SQUAD_PM_STOP_WAIT` that is not a number from 0 up means the default.
- The conductor's log keeps one line when the launcher starts the sessions.
- The end-to-end script runs one check alone with `--only 3` (or `--only 2,6`),
  exits non-zero when a requested check is never reached, asserts the stop fix
  in check 6, and turns plugins off only when `E2E_DISABLE_PLUGINS` names them.
- New settings `pm_remote_control` and `pm_push` (`on` by default, as before:
  the management session starts with Remote Control and may push). With `off`
  the launcher passes no `--remote-control`, and every launched session's flag
  settings turn `remoteControlAtStartup` or `agentPushNotifEnabled` off, so a
  Remote Control at startup turned on in your own settings stays off too.
  `squad status` shows Remote Control and push for each role; `squad doctor`
  shows what the two settings do and flags any value but `on` or `off`.
- The end-to-end script registered its sessions with Remote Control on the
  signed-in account and could send push notifications. It now always runs with
  both off, and refuses to launch when the `squad start --dry-run` command line
  or flag settings of either session would carry either. Its names carry the
  `e2e-` prefix (zellij session `e2e-squad-<hex>`, sessions `e2e-<hex>-work`
  and `e2e-<hex>-board`). On every exit, a failed check, Ctrl-C, TERM or HUP
  included, it kills its zellij sessions and its Claude Code processes (each
  only once its command line shows the run's own name) and deletes its folder
  and transcripts; the shell entry's exit trap and the next run clean what an
  earlier run left, and `--keep` keeps files, never sessions. Results are
  printed at the end rather than left in the run folder.
- The empty shell tab of a newcomer's very first zellij session is now tidied:
  with no session at all, zellij lists nothing and exits 1 saying so, which the
  launcher took for a failed listing and so closed nothing. That one answer now
  counts as an empty listing; any other failure still closes nothing.
- `squad alert --text='TEXT'` posts the alert inline, like `squad relay add
  --text`, so an unattended management session need not write a file;
  `--text=` or `--` takes text that starts with `-`, and empty text is refused.

Claude Code, the Project Manager launcher (first part of two conversations):

- `squad start` opens the Project Manager through a new launcher with one
  record per role. A role is live while its recorded process runs, not because
  a tab has its name, so after a crash or a reboot its tab is closed and the
  conversation resumed with no question asked.
- New setting `pm_sessions`. The default, `one`, keeps a single Project Manager,
  now in `conductor_tab`, where the conductor watches and wakes it. The 0.9.1
  `squad start` tab was never woken. `two` (not the default yet) adds a
  management session in `management_tab` for the Decider; the hooks, the relay
  and the conductor changes it needs follow.
- New flags `--background` (never focus or attach) and `--repair` (close extra
  tabs of a role by id). A 0.9.1 Project Manager is adopted after one `/exit`.
- A tab is closed without `--repair` only when it is proved to be the role's own
  and its conversation proved ended. Another tab of the role's name, or an old
  Project Manager tied to no running process, needs `--repair`.
- A 0.9.1 Project Manager started by `squad start` is now refused with the `/exit`
  hint instead of being focused. Until the Decider types `/exit` there, each
  conductor tick logs a failed start with that hint.
- `squad start` from a plain terminal now opens the Project Manager in the zellij
  session (`conductor_session`, default `claude`, created if needed) and attaches
  you, where 0.9.1 refused with "Run inside Zellij".
- `squad relay add|sent|seen|ack|list`: every message between the two sessions is
  written with an id before it is sent and acknowledged by the receiver after it
  has acted. The receiver checks `squad relay seen ID` before writing, so a resend
  of a message it already has reaches the Decider once. A cut-off last line in the
  relay file no longer swallows the next message.
- `squad alert --file F` posts an alert on the running sprint issue, the
  management session's fallback when a phone push is not sent. It refuses a public
  repository unless `alert_public_repository: allow` is set.
- Hooks for the two sessions: the role and relay line at every start, resume and
  compaction; waiting relay items on each management prompt; the work session's
  turn end asks for resends after 30 minutes (twice at most), answers to open
  questions, today's STATUS after `status_time` (the quiet-days line has its own
  mark), a fresh briefing in UTC, and `squad alert` once for a DECISION or WARNING
  still not acked after both resends. Marks are written only once the reply is
  built. A session
  started by hand in a role's tab gets its role text and a warning.
- A session's tab rename at start, and its reset at end, now target the pane's
  own tab by id. Before, they renamed whichever tab was focused, which could be
  the one the Decider was using. With `pm_sessions: two` nothing renames a tab.
- `pm_sessions: two` still waits for the conductor changes before it becomes the
  default.
- The management session may read the board only as `squad board`; it is not
  allowed `board restore` or `board snapshot`.

Claude Code, the conductor and the CLI for the two conversations:

- With `pm_sessions: two` the conductor watches and wakes the work session only,
  decides liveness by the work record's process, reopens a lost management
  session in the background without spending a turn, and never focuses a tab or
  attaches. After a reboot the launcher brings the zellij session back before any
  tab is read, so the tick no longer stops at "could not read the tabs".
- In both modes the conductor's start goes through `squad start --background`, so
  a client attached to the zellij session is put back on its tab.
- The activity hook records a role session's role, only for an exact launch and
  session match. A management session is never selected for a wake, and a usage
  limit there schedules none.
- New `squad stop [--force]`; `squad status` adds one line per role; `squad doctor`
  checks the Claude Code version floor, zellij, bypass acceptance and, with two
  sessions, inbound messages, names, records and hand-started conversations.
- With no `conductor_session` in the settings file, the conductor restores and
  starts the Project Manager in the zellij session its records name, not in the
  default `claude` session. With `pm_sessions: one`, a record's session counts
  only while its process runs, so a stale record cannot lead a tick to start a
  second Project Manager beside one started by hand.
- A resumed session keeps its session id, so its `SessionStart` now updates the
  activity record's zellij session, pane and process. Before, the conductor kept
  looking in the old pane and could not wake a session after a restore.
- `squad stop` does not cut a turn running in the management session, even with
  `--force`, and a refused stop says that the conductor stays held until
  `squad start`. Doctor flags a `crossSessionInbound: refuse` in any settings
  file, even when another file sets `accept`.
- The default `conductor_background_grace_minutes` is now 45, down from 120. Any
  hook activity already restarts the grace, so a background agent that works
  keeps it open; only a hung agent or a silent background shell holds the wake,
  and before it held it for two hours. A wake that lands while a long shell still
  runs costs one short turn.

Claude Code, board chat retired:

- The hooks that hid unlabelled Project Manager text are gone, with
  `squad board-chat`, `squad log`, the work log and the `board_chat` and
  `board_log_days` settings. Every Project Manager message now shows. For
  labelled reports, `pm_sessions: two` gives you a management session whose
  rule, in its role file, is the one rule text; the plan, retro and
  project-manager skills cite it.
- A project that still sets `board_chat` or `board_log_days` starts as before.
  The session start prints one line naming the ignored keys and what replaces
  them, and `squad doctor` prints the same as a NOTE. Doctor also notes
  `board_status_time` and `board_quiet_days`, read as `status_time` and
  `quiet_days` for this release.
- With `pm_sessions: one` there are no labels and no end-of-day or quiet-days
  STATUS ask any more; `pm_sessions: two` brings both back. Doctor says the
  status keys apply only with `pm_sessions: two`.
- The unsaved-work warning at the end of a turn is always shown again.
- Housekeeping removes the old `<scratch_root>/board-chat/` folder 30 days after
  its last write.
- `/squad:init` leaves the board chat keys out.
- See [migration](docs/guides/migration.md#board-chat-retired).

## 0.9.1 — 2026-12-04

Board chat:

- A Project Manager started by hand (`claude` or `claude --resume` typed in the
  conductor's tab) now runs with board chat. Before, only a session launched by
  `squad start` carried the board state, so a PM started any other way showed
  every message and wrote no work log, silently. Its session-start hook now
  recognises it (interactive, in `conductor_tab` of `conductor_session`, board
  chat on), records its session id, and gives it the whole rule, again after
  every compaction. Other tabs, headless runs and legacy meetings are untouched.
- `squad board-chat status` lists every Claude Code session running in the
  project and says whether its board hooks act for it, and if not, why and how
  to start it so that they do.
- The Stop hook waits up to 3.5 seconds, longer than the display hook's own
  3-second limit, for the display hook to log the turn's last message. In an
  interactive session the two ran at once, so a shown ANSWER could read as no
  reply and the turn was continued to answer again.
- A session recorded in the PM's tab and later resumed in another tab,
  outside zellij or headless loses that record at its session start, so its
  text shows and its turns are not blocked. A tab zellij could not read keeps
  the record, so a compaction in the PM stays in board chat.

Conductor:

- The pane's layout test recognises the agent panel the harness now draws
  under the input box while agents run. Before, the extra lines refused every
  wake while an agent was listed, without end.
- After more than two refused wakes in a row the conductor alerts the owner
  once, with the reason, through `conductor_alert_command`, and not again until
  a check refuses nothing. The command may take 30 seconds at most; then it is
  stopped and the log says so. The Claude Code guide gives an example that
  comments on a tracker issue with `gh` and mentions the owner, which does not
  depend on the terminal. `scripts/push-alert.sh` tries a Claude Code push
  notification instead, but no push from it has been delivered yet: Claude Code
  declined every trial because it judged the owner active, and a declined push
  means nobody is told.
- Background tasks still due keep an idle session from being woken for
  `conductor_background_grace_minutes` (120 by default) without activity, a
  setting now, and the log line states the limit.

## 0.9.0 — 2026-12-02

Board chat for the Project Manager (Claude Code, opt-in with `board_chat: on`).

- The rule is one file, `docs/board-chat.md` in the Claude Code plugin, at most
  2,500 characters: five labels (DECISION, WARNING, DONE, STATUS, ANSWER), the
  ordered questions that pick one, and a form for each. A repository check keeps
  it under the cap and defining every label.
- With `board_chat: on`, `squad start` passes the rule to the main PM as part of
  its system prompt and names the session's board state in `SQUAD_BOARD_STATE`.
  The conductor's relaunch uses the same launcher. Planning and retrospective
  meetings, Codex, hand-opened sessions and subagents get neither.
- New settings `board_chat` (default `off`, so an upgrade changes nothing),
  `board_status_time` (`17:30`), `board_quiet_days` (`2`) and `board_log_days`
  (`30`).
- `squad board-chat on|off|status` switches the mode for the project at once and
  shows where the work log is.
- At session start, resume, clear and after compaction, a hook writes the mode and
  settings for the other board hooks and reads the work log back to the PM: the
  labelled messages of the last seven days in full, then the newest hidden
  entries, within 9,000 characters. A PreCompact hook asks the summary to keep
  labelled messages, open decisions and promised dates.
- A MessageDisplay hook hides every PM message whose first word is not a label,
  and every labelled one whose first three lines carry an internal reference
  (issue or pull request number, hash, branch, path) or open with a work verb.
  A WARNING always shows; a check it fails is recorded and noted to the PM at
  its next turn. The first non-blank
  batch decides for the whole message. Any error, timeout or failed log write
  shows the text. Hiding is display-only: Claude and the transcript keep everything.
- The hooks write the work log, `<scratch_root>/board-chat/log/YYYY-MM-DD.jsonl`:
  every message shown or hidden, every prompt with its origin (`typed`, or `auto`
  for agent notifications, `[wake]` prompts and the conductor's wake), and every
  switch of the mode. Appends are locked, so parallel writers keep whole lines.
- `squad log [--since 2h] [--shown] [--day YYYY-MM-DD]` prints the log as plain
  text.
- A Stop hook closes each PM turn. It writes a `turn` record with the final
  message when the display hook did not log it, and asks the PM to continue at
  most once per turn, only where hiding would lose something: a DECISION or
  ANSWER hidden by a check; a typed prompt with nothing shown (a prompt matching
  one of the session's scheduled prompts is not counted); an agent's turn whose
  hidden last message names an exception cue; a DONE or STATUS hidden by a check;
  and the end-of-day STATUS, or an on-track line after `board_quiet_days` quiet
  working days, asked once a day. A WARNING that failed a check, and every other
  check on a shown message, becomes a note the prompt hook hands to the PM once
  at its next turn. No reason or note asks the PM to account for its own slips.
  On any failure it blocks nothing.
- With board chat on, the unsaved-work warning at the end of a turn goes to the
  PM as a note for its next turn instead of onto the screen.
- A repository check keeps the Stop hook's block reasons and notes to the labels
  the rule defines.
- The session-start hook removes day logs older than `board_log_days` and the
  files an interrupted message or turn left once they are a day old, never
  today's; `housekeeping.sh` lists (`--dry-run`) and prunes the same.
- `squad doctor` checks `jq` and `flock` when board chat is on and says plainly
  that every message shows without them ("jq and flock are missing" when both
  are); the session-start read-back says so too.
- `/squad:init` proposes board chat on for a new project; an existing project
  stays off until `squad board-chat on`.
- The Stop hook reads only what each check needs (about 0.18 s with 20,000
  records a day, down from about 0.9 s), writes the notes header once under
  parallel stops, keeps its once-per-turn mark until a prompt hook runs for that
  prompt again, and takes as an exception cue only wording addressed to the
  Decider ("need a decision", "should I", "waiting on you", the word "decider"
  but not an `action-for-decider` label) or a forecast or exposure word such as
  "at risk", "exposed" or "overrun", so "approved" or "security review passed"
  in a routine note no longer costs a continuation.
- Harness messages always show. A PM message that starts with one of the
  harness's own error prefixes (`API Error`, `Not logged in`, `Invalid API key`,
  `OAuth token`, `Prompt is too long`, `Credit balance is too low`,
  `Request timed out`, `You've hit your`, `You've reached your`,
  `You're out of usage`, `Claude AI usage limit`) shows whatever its label and
  is logged with the gate `harness`; a prefix split across batches or after a
  blank batch is held to the next batch. It counts for no Stop check and does
  not end a quiet spell.
- A StopFailure hook writes a `failure` record with the error kind and the
  harness's error text when a PM turn ends on an API error; `squad log` and the
  session-start read-back say the turn failed. No corrective reply follows a
  failed turn.
- A session start caused by compaction keeps the `turn/` and `msg/` files, so a
  long turn keeps its once-per-turn mark; startup, resume and clear prune them.
- `/squad:init` keeps an existing project's `board_chat` value on a re-run, or
  writes `off` when the key is missing.
- The read-back says when the shown messages filled it and hidden entries were
  left out, and no longer lists empty turn records.
- The project-manager, plan and retro skills link to the rule.
- The selftest pins the PreCompact hooks to exactly the two expected, and the
  StopFailure hooks to the activity record and the board chat failure record.

## 0.8.0 — 2026-12-01

The conductor wakes an open but idle Project Manager session (Claude Code).

- A session whose tab is open but which sits idle while work is In progress is
  woken with a fixed resume message, instead of being skipped as alive. Hooks
  at every turn boundary keep a small activity record per session under
  `<scratch_root>/conductor-sessions/`.
- After a usage limit the wake is event-driven: when a turn, or an agent it
  started, ends on the limit, the hook reads the reset time and schedules one
  one-shot systemd user timer for a little after the reset. No wake is sent
  before it. A busy session defers it; a wake that meets the limit again
  schedules the next, up to a cap.
- Only the harness's own records report a limit: the `StopFailure` hook input
  with `error: rate_limit`, the transcript's API-error entry (recognised by its
  fields, read for its structured reset time) and the harness's notification
  of an agent that failed on the limit, in its fixed form, read only from an
  entry the harness marks with `origin.kind: task-notification`, holding
  exactly one `" failed: ` and one pair of summary tags, and read only after
  that `" failed: `, so the agent's model-written description cannot supply a
  reset. Assistant
  text, prompts (typed, pasted or queued), the queue's own records, tool
  inputs and tool results are never read for one. A reset more
  than five minutes past or eight days ahead is rejected and does not silence
  the backstop; the status-line usage reading only fills in a missing time for
  a limit the harness already reported.
- The ten-minute tick is the backstop: it wakes only when no one-shot is
  pending and no known reset is ahead, with a 15, 30, 60, 120 minute backoff and
  a cap of four per idle period, never while a turn runs, a dialog waits, the
  input holds typed text or nothing is In progress.
- The text is typed by zellij pane id, so focus and the current tab never
  change, and only when the pane passes a layout test that fails closed:
  exactly one input box, empty, last on the screen with at most four status
  lines below it, no numbered line in it or below it, no numbered line with
  the selector arrow in the last 40 lines above it, and no menu hint, `(y/n)`
  or permission words around it. After the paste the pane is read again
  and Enter is pressed only if the same test passes and the box holds exactly
  the pasted text; otherwise no key is sent and the log says `screen changed
  after paste`. Two windows of one zellij call each remain (before the paste,
  and before Enter); the guide describes both. The screen layout is not a
  documented contract, so a harness update can make the wake refuse to type.
  The text is the plugin's constant or one settings line, restricted to plain
  prose characters, one line, with no control characters and no `!` or `/` at
  the start, at most 600 characters in all (a longer line is refused and the
  default is typed, so a paste the harness would show as a placeholder is
  never left in the box), and is never built from board or issue content.
- A record whose harness process the hooks could not find is never typed
  into. The wake's records, hold, log and locks are owner-only.
- `squad.sh hold "<reason>" [--until <time>]` and `squad.sh release` set and
  clear a hold, which stops starting, scheduling and waking and cancels
  pending one-shots; `squad.sh settings` shows it, and `release` also removes
  a hold that is a dangling link. An empty hand-made hold
  file still holds, and an unreadable or malformed one counts as in force.
  `conductor_wake: off` cancels pending one-shots too.
- Every conductor run logs exactly one line, including the new `timer` and
  `wake` outcomes; the session-created note joins the `started` line.
- New settings: `conductor_wake`, `conductor_wake_after_minutes`,
  `conductor_wake_after_reset_minutes`, `conductor_wake_limit_repeats`,
  `conductor_wake_message`, `conductor_tab`.

## 0.7.0 — 2026-10-19

The public release of 0.6.1 and 0.6.2, with the review cycle as the rule.

- The review cycle is the rule, in a new shared document
  (`docs/roles/review-cycle.md`) that the engineer, engineering-reviewer,
  project-manager, plan and retro skills follow: machine gates before any
  Reviewer, pull requests of about 400 non-test lines, one review scoped to the
  diff and the acceptance criteria with each finding blocking or note, notes do
  not block, a named fix checked by the merger with no second review unless
  behaviour changes, fixtures never written by the Engineer, two full suites at
  once at most, one cold run mid-sprint.
- The piece template has three headings: Why, What, How. The Why says, in
  plain words, the reason, the consequence of not doing it and the goal it
  serves; the acceptance test sits under How. `squad.sh issue` writes this body
  when none is given, and every follow-up issue carries all three.
- `review-record` writes the verdict line `squad.sh merge` reads
  (`Verdict: merge`, `merge after named fixes` or `do not merge`, then the
  reviewed head); before, its `Verdict: pass` line was refused by `merge`. The
  reviewer skill gives the exact form and the pass marker.
- `squad.sh merge` finishes the close-out when a step fails after GitHub has
  merged, such as one card move, and lists the failures at the end (exit 1).
- `squad.sh issue` checks the GitHub rate budget before it creates anything,
  as the board writes do (`board-backup.sh budget`); the runtime's
  issue-create path checks it again before adding the card.
- `selftest.sh` runs clean in an installed or archived plugin: the manifest
  check needs the checkout's marketplace file and is skipped without it.

## 0.6.2 — local build; released in 0.7.0

- `claude-quota` reads both meters: all models, and every per-model weekly
  meter in the status line's usage file (`fableUsage` today, setting
  `model_usage_file`). Each gets a line; the verdict comes from the meter with
  less headroom. A reading above 100 is the provider limit, kept as read.
  `quota-note` and the conductor use the plugin's own reader first.
- Board writes take one full backup per session (refreshed after an hour)
  instead of one per write, read only the card they change, and pause between
  writes (`SQUAD_WRITE_PAUSE`, default 3 s). `squad.sh place` sets status,
  sprint, iteration and estimate in one call.
- `squad.sh merge <pr> <issue>` checks the Reviewer's verdict, records the pass
  after named fixes, finishes, moves every closed issue to Done and posts the
  close-out with the Implementer's cost line. `launch` and `at-pr` do the board
  upkeep and keep an `<!-- in-flight -->` line in the issue body. `verdict`
  prints the last report's verdict line and sha.
- Claude Code 2.1.299: every hook reads its input before any early exit; a
  hook-written hand-over (PreCompact, which idle compaction now fires) reads
  the in-flight lines from the board and carries the last hand-over's next
  actions and waits instead of claiming none. Idle compaction stays on.

## 0.6.1 — local build; released in 0.7.0

- `gitw.sh start` creates each piece's worktree under `<scratch_root>/worktrees`
  (or `worktree_root`) from `origin/main` and never switches the checkout it runs
  in. A second start of the same piece reuses its worktree.
- `housekeeping.sh` prunes the Docker build cache and anonymous dangling volumes
  (named volumes are listed and kept), makes read-only scratch trees writable
  before deleting them, reports a failed delete and carries on, exiting 1.
  `--skip-docker` leaves Docker alone.
- `claude-quota` and `codex-quota` print the same verdict when run as
  `bash <path>`, as the plan and retro skills call them.
- Claude Code: the PreCompact hook declares `onFailure: "block"`, so a hand-over
  hook that cannot start or times out blocks compaction; the warn-only Stop hook
  stays fail-open. The PM passes the Agent tool's `effort` when a role sets one.
  Development baseline Claude Code 2.1.295.
- Claude Code retires the job runtime by default (`job_runtime: off`): Status on
  the board is the state, claims, checkpoints, Stage, Responsible role and the
  `metrics` output are retired, and In progress or In review cards are never
  dispatched twice. `job_runtime: on` keeps them; Codex keeps them by default.

## 0.6.0 — 2026-09-30

- Replace the model-backed Administrator with one main Project Manager session
  for planning, delivery and retrospectives; keep routine administration in CLI scripts.
- Add `squad start`, guarded PM identity checks and shared interactive/recovery
  session ownership. Preserve exact native identities and refuse duplicate launches.
- Force medium reasoning effort for new Codex Sol Engineer and Engineering
  Reviewer jobs; record effort at claim and reject mismatches at bind.
- Update both plugins, role contracts, README, guides and migration instructions.

## 0.5.2 — 2026-09-30

- Set Codex Engineer and Engineering Reviewer defaults to `gpt-6.1-sol`.
- Update setup templates, README, examples and model-upgrade guidance, including
  reasoning-effort defaults and preservation of project overrides and active jobs.

## 0.5.1 — 2026-09-23

- Share short-lived board reads across commands while revalidating each selected
  task directly before claims; reduce nested readiness query sizes.
- Group field handoffs into one fresh backup, prevalidated journal and targeted
  verification; avoid writing unchanged values.
- Back up issue-only blocker edits at issue scope without exporting the board.
- Coordinate typed GraphQL/REST requests across local projects, record usage and
  defer retries durably; wake after cooldown while preserving user pauses.
- Use REST for typed issue/PR reads and conditional single-page reply polling.
- Document free-account operation, measured coverage and remaining API boundaries.

## 0.5.0 — 2026-09-23

- Make the PM responsible for delivery resolution and all user escalations, with
  explicit delegation and provenance for new user requests.
- Add bounded PM diagnosis claims without unlocking blocked implementation.
- Observe GitHub replies with durable deduplication, paginated reads and deferred
  rate-limit backoff; require PM assessment before resolving authority.
- Package six role job descriptions and persist startup context for every claim.
- Add private Git-versioned decisions and lessons, with PM review, expiry and retirement.
- Avoid deprecated Project Classic queries when updating review verdict labels.
- Reorganise the README and add a complete decisions-and-learning guide.

## 0.4.6 — 2026-09-22

- Upgrade Codex defaults and new-project templates to GPT-6-Luna and GPT-6-Sol.
- Add read-only model upgrade discovery from the Codex catalogue, preserving
  custom settings, unfinished jobs and recorded execution models.
- Document Sonnet 5, Fable 5.1 and Opus 5.5 alias mappings, harness requirements
  and safe model changes between jobs and Administrator sessions.

## 0.4.5 — 2026-09-22

- Make readiness exclusions actionable with blocker categories, named owners,
  next actions, user-action flags and explicit claimability.
- Add visible orange user-action labels and readable PM requests, preserving
  explicit Project Status and backing up/journalling writes.
- Add a deterministic continuation list, bounded PM metadata-repair claims and
  mandatory owned handoffs before acknowledgement.
- Require input/authority/brief assessments before delivery claims; retain holds
  after blocked jobs are acknowledged until resolution is recorded.
- Batch readiness dependencies and labels with bounded rate-limit handling.

## 0.4.4 — 2026-09-22

- Launch direct planning and retrospective conversations in project-scoped Zellij
  tabs with the configured Project Manager model and effort for each harness.
- Focus existing meetings, checkpoint discussions, resume captured session IDs,
  and record idempotent outcome events without changing execution pause state.
- Keep meeting startup/end/compaction hooks separate from Administrator tab naming,
  handover publication and implementation-file reminders.
- Add fixture coverage and an opt-in real Zellij smoke test for both plugins.

## 0.4.3 — 2026-09-22

- Fix Status migration and Sprint-option creation dropping existing option IDs,
  colours and descriptions, which could clear populated item values.
- Save local Git-versioned board snapshots before migration, option updates and
  board writes, isolated by GitHub host, owner and project number.
- Add paginated board exports and confirmed restore previews with state hashes,
  rate-budget preflight, bounded backoff and durable interruption journals.
- Restore supported item values and view settings; explicitly block unsupported
  differences, deleted identities and incomplete snapshots.
- Document private backup storage, retention, multi-project operation and recovery
  limits. GitHub does not provide atomic whole-board restoration.

## 0.4.2 — 2026-09-22

- First tagged GitHub release, with automated validation, source packages and checksums.
- Fix paginated GitHub operations on GitHub CLI 2.46.0 and check the minimum in doctor.
- Add Spec-Driven Development guidance from agreed requirements through reviewed delivery.
- Clarify committing setup before worktrees, clean test artifacts, prerequisite handling
  and explicit quota-policy authority.
- Refresh pinned CI actions after validating their updates.

## 0.4.1

- Adopt Apache-2.0 for original Squad code and documentation.
- Include LICENSE and NOTICE in both plugin distributions and update contribution terms.

## 0.4.0

### Added

- A Linux installation helper and a short `squad` CLI with harness detection,
  project selection, diagnostics and recovery/Git command groups.
- A first-project tutorial, explicit platform and account requirements, detailed
  feature matrix, configuration reference and troubleshooting guide.
- Contribution, security and community guidance; CI, issue forms, dependency
  updates, packaging checks and clean-publication tooling.

### Changed

- Self-contained plugins now live at `plugins/codex/squad` and
  `plugins/claude-code/squad`. Marketplace and plugin names remain `squad`.
- Shared runtime source and tests have one canonical location and checked package
  copies. Installed skills carry their runtime reference in both distributions.
- Recovery launchers use distinct harness-specific filenames.
- New project templates use a project-specific durable state path.
- Test fixtures no longer depend on a developer's home directory.

### Compatibility

- Existing local settings, worktrees and pauses are preserved. Updates do not
  authorise work to resume. Follow the migration guide before reinstalling recovery.
- Linux remains the supported target. Claude needs an external quota collector;
  the two recovery adapters have different capabilities and check intervals.

## 0.3.1

- Claude default assignments: Sonnet for administration, Fable for project
  management and architecture, Opus for engineering and engineering review.

## 0.3.0

- Six specialised roles, native completion-driven coordination, durable job
  claims/checkpoints, policy overrides, dependency tracking and reviewed-head
  merge guards.
