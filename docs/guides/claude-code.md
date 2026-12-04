# Squad on Claude Code

Install with `claude plugin marketplace add josemodena/squad` and
`claude plugin install squad@squad`. Start a new session after updating.
Settings live in `.claude/squad.local.md`; `/squad:init` configures the project.

Run `squad start` in Zellij to open or resume the main Fable/high PM session.
Planning and retrospectives happen in that conversation.

The Project Manager uses native subagents and background completion notifications.
It can coordinate other work while children run and need not end merely to wait.
Role defaults use Fable 5.1 for project management
and architecture authoring/review, and Opus 5.5 for engineering authoring/review
through the `fable` and `opus` aliases. Use Claude Code 2.1.280 or later
for Opus 5.5. Provider mappings and overrides can differ; see
[model updates](model-updates.md). Set
project overrides explicitly at dispatch. The PM runs as the main session; four technical subagent definitions
and five role skills ship in the plugin; old implement/review skill invocations remain aliases.

The deterministic execution/tracker CLI, checkpoints, quota-policy override and
review-gated submit/finish commands match Codex. Usage still comes from the
configured status-line collector; the policy command does not fabricate readings.

The optional systemd/Zellij conductor retains its harness-specific terminal guard
and cadence. In native mode it only requests durable recovery when capacity allows.
It cannot infer exact worker termination from Codex rollout records; an unknown
Claude worker needs native inspection before replacement. Preserve user holds.

See [the workflow](workflow.md), [commands](../reference/runtime.md), [migration](migration.md) and
[capability differences](../../README.md#features-and-support).

## Install terminal recovery

Run `squad --harness claude-code doctor --recovery`, then
`squad --harness claude-code conductor install --no-enable` from the project.
The supplied timer checks every ten minutes and uses the configured Zellij
session/tab. Inspect the generated environment and hold path before enabling
`squad-conductor.timer` with `systemctl --user enable --now squad-conductor.timer`.
Do this only after explicitly deciding to run unattended.

This adapter currently supports one configured project per OS user. Installing
it for another project replaces that global configuration. Use interactive
coordination for additional Claude projects. Codex's adapter has per-project
instances. The two harnesses use separate launcher files.

The usage collector is an external prerequisite, including for native dispatch.
See [the reading contract](../reference/configuration.md#claude-usage-data).

## Wake an idle session

From 0.8.0 the conductor also looks after a Project Manager session that is
still open but has stopped working: its tab exists, yet it sits at an empty
prompt while pieces are In progress. That happens after a usage limit, after
a turn that ended on an API error, and after any other silent stop. Nothing
here depends on a model remembering to schedule its own restart; hooks and
timers do it.

**What records activity.** The plugin's hooks run at every turn boundary
(`UserPromptSubmit`, `Stop`, `StopFailure`, `SubagentStop`, `PostToolBatch`,
`PermissionRequest`, `AskUserQuestion`, `Notification`, `SessionStart` and
`SessionEnd`). They keep one small JSON record per harness session under
`<scratch_root>/conductor-sessions/`: when the last turn started and ended,
whether it ended normally or on an API error, whether a permission or question
dialog is waiting, the background tasks and scheduled wake-ups still due, the
zellij session and pane the harness runs in, and its process. A record whose
session ended, whose process is gone, or that is not the newest for its pane is
never used, so a stale file from a dead session cannot wake a new one.

**The wake after a usage limit is event-driven.** When a turn ends on a usage
limit, or an agent it started is cut off by one while the main turn ends
cleanly, the hook reads the reset time and schedules one one-shot systemd user
timer (`squad-wake-<session>`, visible in `systemctl --user list-timers`) for a
little after the reset. No wake is sent before it. Only the harness itself can report a limit, and
only these three records are read for one:

1. the hook's own input, when `StopFailure` carries `error: rate_limit`: the
   rendered notice it starts `last_assistant_message` with;
2. the harness's own API-error entry in the session transcript, recognised by
   its fields (an assistant entry the harness synthesised, with
   `isApiErrorMessage` true and `error: rate_limit`), never by its text: its
   structured `apiErrorParams.rate_limit_info.resetsAt` or
   `quotaLimits.resetsAt`;
3. the harness's own task notification of an agent that failed on the limit,
   recognised by the field the harness sets from where the text came from: a
   `user` entry whose `origin.kind` is `task-notification`, with text content,
   or, for a notification that arrived during a running turn, a
   `queued_command` attachment whose `commandMode` and `origin.kind` are both
   `task-notification`. Its summary must then have the fixed form
   `Agent "..." failed: ... You've hit your 5-hour limit · resets 5am (UTC)`;
   12- and 24-hour times, weekdays, dates and named time zones are read.
   The quoted description is chosen by the model that started the agent and
   reaches the summary unescaped, so the parse is anchored against it: the
   whole notification must hold exactly one `" failed: `, one opening and one
   closing summary tag, and the limit text and reset time are read only from
   the harness's reason, the part after that `" failed: ` up to the closing
   tag, which must be the notice from its start. A description that holds a
   quote and `failed:` makes a second `" failed: ` and the notice is ignored;
   one that holds the limit text without them sits before the harness's
   `" failed: ` and is never read.

Assistant text, prompts, tool inputs and tool results are never read for a
limit, whatever they contain, so a fetched page or a model's reply that quotes
a notice, or even a whole API-error record, changes nothing. A prompt a person
types or pastes is written with `origin.kind: human` (or no origin), one they
queue during a running turn as a `queue-operation` record and a
`queued_command` attachment with `commandMode: prompt` and `origin.kind: human`,
and a tool result as a
`user` entry with list content and no origin; none of these is read, even when
its text is a perfect copy of a notice. The queue's `queue-operation` records
are never read at all, because they say nothing about where their text came
from. A reset time more
than five minutes past or more than eight days ahead is rejected and logged.
Once one of the three has reported a limit, and only then, the status-line
usage reading the quota command uses (its `five_hour` and `seven_day` windows
carry `resets_at`) may supply a missing reset time, within the same window.
A limit with no accepted reset time schedules nothing and does not silence the
backstop.

When the timer fires it types the resume message once, if the session is idle.
If a turn is running, a dialog is open or the screen changed during the paste,
it defers ten minutes, up to six times. If the wake meets the limit again, the next reset is read and the next
one-shot scheduled, up to `conductor_wake_limit_repeats` times. The harness's
own automatic continue after a limit still works; the scheduled wake comes a
little after it and takes over whatever that continuation did not restart.

**The ten-minute tick is the backstop.** While the tab is alive, each tick
decides between a skip and a wake. It wakes only when all of these hold: no
one-shot is pending and no known reset is still ahead; no hold is in force;
the session's record shows no turn running and no dialog waiting; no
background task is still due to report back (for at most
`conductor_background_grace_minutes`, 120 by default, without any activity:
an agent that stopped without reporting back does not hold the wake for ever,
and the log line says so); the session has been idle for
the first step of `conductor_wake_after_minutes` (15 minutes by default); at
least one board item is In progress; the cap for this idle period is not
reached; and the pane shows an empty input prompt. Later wakes in the same idle
period wait for the next step (30, 60 and 120 minutes by default), and the
number of steps is the cap. A prompt from anyone other than the conductor ends
the idle period and resets the count. A turn that shows no activity for 90
minutes counts as interrupted, because pressing Esc ends a turn without a
`Stop` hook.

**How the text reaches the tab.** The conductor finds the harness's pane by its
zellij pane id, pastes the message there with
`zellij --session S action paste --pane-id terminal_N`, and presses Enter with
`send-keys --pane-id`. Neither command moves the focus or switches anyone's
tab. Before pasting it reads the pane with `dump-screen --pane-id`, and it
pastes only when the screen passes this layout test:

- no `esc to interrupt` (a running turn) and no usage-limit wait of the
  harness's own in the last 40 lines;
- exactly one input box is visible (a rule, a line starting with `❯`, any
  continuation lines, a rule); two candidate boxes, such as a dialog's own
  text field above the prompt, stop the wake;
- that box is the last thing on the screen: at most four status lines follow
  its closing rule, none of them a rule, a `❯` line or a numbered line
  (`1. Yes`);
- no line inside the box shows numbered choices (`❯ 1. Yes`, `2. No`);
- none of the last 40 lines above the box shows a numbered line with the
  selector arrow before the number (`❯ 1. Yes`), and none of the last 40
  lines above or below it shows `Esc to cancel` or a similar menu hint
  (`Enter to confirm`, `Press Enter`, `Tab to amend`, `↑/↓`), `(y/n)`, or a
  permission choice such as `don't ask again`;
- the box is empty (a dimmed suggestion counts as empty).

Anything else counts as a dialog and nothing is pasted, and the log says which
line stopped it. A reply above the box that ends in a numbered list, a table,
a code block holding `1. Yes` or a question in words passes, because a reply
draws no selector arrow. A reply that quotes a dialog verbatim, arrow and all,
stops the wake: a safe false refusal. After the paste it reads the pane again and presses Enter at once,
only if the same layout test passes and the box holds exactly the pasted text.
Otherwise it presses nothing at all, not even a key to clear the box, logs
`failed  screen changed after paste: ...` (saying whether the text was left in
the input box) and leaves the retry to the scheduled wake's deferrals or the
tick's capped steps; a withheld Enter counts as one of the tick's wakes. If the
harness shows a long paste as a placeholder instead of the text, that also
withholds Enter, which is why the message is capped at 600 characters.

**The message.** The text is fixed. It starts with
`Squad conductor, automatic wake-up.` and then, by default:

> This is not a message from the owner: the session has been idle while work is
> In progress. Read the board with squad.sh board. Find every piece In progress
> or In review that has no agent running, and its worktree. Take each one over
> with a fresh agent, following this project's rules. If you must wait for the
> owner, set a hold with squad.sh hold "reason" and stop. This message implies
> no approval or decision by the owner.

A project may replace everything after the first sentence with one line,
`conductor_wake_message`, in its settings file.

**Security.** The session that receives the wake usually runs with broad
permissions, so the typed text is never built from data: not from the board, an
issue or pull request title, a transcript or a log. It is the plugin's constant
or the project's own settings line, and it is limited to letters, digits,
spaces and `. , : ' " ( ) ? ! / _ -`, so even a pane that holds a shell instead
of the harness would not read it as a pipeline, redirection or variable. The
settings line must be one line, with no control character or escape sequence,
and may not start with `!` or `/` (the harness reads those as a shell or slash
command). A setting that breaks any of this stops every wake and says so in
the log. A setting that makes the whole text (with the fixed first sentence)
longer than 600 characters is refused too, but the default message is typed
instead and every log line says so: the harness shows a long paste as a
placeholder, which the screen check can never confirm, so such a message would
sit in the box on every wake. The harness's threshold is not documented and is
commonly given as 800 characters; 600 keeps a margin and leaves 140 characters
over the default text. The board is read only to count items In progress.

*Who is trusted.* Anyone who can write the project's settings file
(`.claude/squad.local.md`) or the environment of the conductor's timer chooses
the message, the scratch root (where the records, the hold and the log live)
and the usage file. That is the same trust as the owner: such a person can
already change what the harness runs. The transcript is not trusted: only the
three harness records above are read from it. Files the wake writes (the
records, the hold, the wake count, the log and their locks) are owner-only
(0600), and so is its records folder (0700), even if they existed with wider
permissions; a scratch root it has to create is made owner-only too.

*What it can and cannot detect.* It can tell, from the hooks, that a turn is
running, that a permission or question dialog was raised, that background tasks
or scheduled wake-ups are due and that the harness reported a usage limit. From
the screen it detects exactly what the layout test above lists: a running turn,
the harness's own limit wait, a missing input box, more than one candidate box,
a box with more than four lines below it, a numbered line below the box,
numbered choices inside it, a selected numbered choice or one of the listed
words in the last 40 lines around it, and typed text. It does not detect a
dialog drawn without any of those marks and without disturbing the box: buttons
with no number (`[ Yes ]  [ No ]`), a free-text question with no hint, a short
unnumbered menu below the box, a numbered menu above the box with no selector
arrow, or one placed higher than 40 lines from the bottom. Nor does it see
keystrokes a person is about to type, or anything that appears after its last
read. The harness's feedback survey (`1: Bad  2: Fine ...`) above the box is
not recognised either, which is harmless: the pasted text holds no digit and
the survey takes no Enter. More than four status lines under the box (a tall
custom status line, say) make every wake refuse; that is safe, and the log
shows it as `the input box is not the last thing on the screen: N lines follow
it`. A record whose harness process the hooks
could not find is never used for typing: the screen check alone shows that an
input box is there, not which session it belongs to.

*The screen layout is not a contract.* The test reads Claude Code's terminal
interface, which is not documented and can change in any release. A change it
does not recognise makes the wake refuse to type and log why, which is safe but
means no wake. The check has not been exercised against every dialog the
harness can draw, and it depends on the harness's layout. After upgrading the
harness, run the opt-in end-to-end test again
(`SQUAD_TEST_ZELLIJ=1 python3 -m unittest tests.test_wake_zellij`) and check
the log of the next real wake.

*The two race windows.* The screen can change after a read, and two windows
remain:

1. Between the first read and the paste: one zellij call, typically a few tens
   of milliseconds. A dialog that opens here receives the pasted text as
   keystrokes. The paste carries no Enter, so the text alone cannot confirm a
   choice, but what a menu does with the letters it receives is the harness's
   behaviour (the default text holds no digit). The read after the paste then
   sees the dialog and refuses Enter, and the log says so.
2. Between the second read and Enter: again one zellij call, a few tens of
   milliseconds. A dialog that opens here (for example from a background task
   or scheduled trigger finishing at that instant) receives the Enter, which
   would accept its highlighted choice. A person typing in either window would
   have their keystrokes mixed with the paste.

The pause between the paste and the second read (half a second) is not a
window: whatever opens then is seen by the second read. The windows cannot be
closed, because zellij offers no way to send a key only if the screen is
unchanged.

**The hold.** A session that must wait for a person sets a hold:

```bash
squad.sh hold "waiting for the decider on #12"
squad.sh hold "release freeze" --until "2030-01-31 18:00 UTC"
squad.sh hold "back after lunch" --until "+2 hours"
squad.sh release
squad.sh settings     # shows the hold, if any
```

A hold stops wakes as well as starts: while it is in force the conductor
neither starts, schedules, fires nor wakes, and every tick logs
`skip    hold: <reason> (until ...)`. Setting a hold cancels every pending
one-shot at once, and the next tick cancels any that remain; a one-shot that
fires anyway logs `scheduled wake does nothing: hold: ...`. A hold with an end
time lapses by itself. The hold is the file `<scratch_root>/conductor.hold`;
an empty file made by hand (`touch`) still works as a hold until it is removed.
A hold file that cannot be read, or whose end time is not a number, counts as
in force until it is released, and the log says so.

**When it cannot type.** The layout test refuses whatever it does not
recognise, so a change in what the harness draws under the input box would stop
every wake. It recognises the status lines and, below them, the agent panel the
harness draws while agents run (a blank line, `● main`, one `◯` line per agent,
at most twelve). When a wake is due and the pane refuses it at more than two
checks in a row, the conductor alerts the owner once, with the reason, by
running `conductor_alert_command` with the alert text as its last argument (no
shell). It does not alert again until a check refuses nothing. Without the
setting the log line says that nobody was told. The command runs inside the
check, so it may take 30 seconds at most; after that it is stopped, with any
process it started, and the log line says that nobody was told. A failed alert
is not retried in that run of refusals.

A dependable alert does not depend on the terminal. This one comments on an
issue on the project's tracker and mentions you there, so GitHub's email and
mobile notifications reach you wherever you are, and the record stays on the
board. Replace `ISSUE`, `OWNER/REPO` and `OWNER` with your own:

```yaml
conductor_alert_command: bash -c 'gh issue comment ISSUE --repo OWNER/REPO --body "@OWNER $1"' squad-alert
```

The alert text arrives as `$1`. GitHub does not notify you of a mention you
wrote yourself, so `gh` must be signed in as another account (a bot or agent
account with access to the repository), not as the owner it mentions.

`scripts/push-alert.sh` in the plugin tries a Claude Code push notification
instead, from a short background session with Remote Control on, and prints
the notification tool's own result. **Its delivery is unproven:** no push from
it has been delivered yet. It depends on Claude Code accepting a push from a
background session, and Claude Code declines whenever it judges you active at
the computer; it declined in every trial so far. A declined push means nobody
is told, and only the conductor's log says so. Use it only alongside an alert
that does not depend on the terminal.

**The log.** Every tick and every scheduled wake writes exactly one line to
`<scratch_root>/conductor.log`: `started`, `skip` with the reason, `timer`
with `scheduled wake at <time>, source <which>`, `wake` with `wake n of N` or
`scheduled wake after the ... limit reset`, or `failed`.

**Settings** (in `.claude/squad.local.md`, all optional):

| Setting | Default | Meaning |
| --- | --- | --- |
| `conductor_wake` | `on` | `off` switches waking off entirely and cancels pending one-shots at the next tick; starting sessions is unchanged |
| `conductor_wake_after_minutes` | `[15, 30, 60, 120]` | Backstop steps: idle time before the first wake, then the wait before each further wake; the number of steps is the cap |
| `conductor_wake_after_reset_minutes` | `2` | How long after a usage-limit reset the one-shot fires |
| `conductor_wake_limit_repeats` | `3` | Scheduled wakes in a row that may meet the limit again before the tick takes over |
| `conductor_wake_message` | the text above | One line that replaces the text after the fixed first sentence |
| `conductor_background_grace_minutes` | `120` | How long background tasks or wake-ups still due keep an idle session from being woken, with no activity at all |
| `conductor_alert_command` | none | Command run once, with the alert text as its last argument, when a due wake is refused at more than two checks in a row, for at most 30 seconds; for example the tracker comment above. `bash <plugin>/scripts/push-alert.sh` also fits, but its delivery is unproven |
| `conductor_session`, `conductor_tab` | `claude`, the Chief of Staff's name as a slug | The zellij session and tab the conductor watches |

**What it needs.** Zellij 0.44 or later (pane ids on `paste`, `send-keys`,
`dump-screen` and `list-panes`), and systemd user timers for the one-shot. To
keep a timer through a logout, enable lingering (`loginctl enable-linger`).
Without `systemd-run` the hook still records the reset time and the next tick
fires the wake once that time has come, up to ten minutes late. A transient
timer does not survive a reboot, nor a logout without lingering. The
conductor's own timer is enabled, so it returns at the next boot or login, and
its ten-minute tick covers the lost one-shot: it fires a scheduled wake that is
overdue, and otherwise wakes with its backoff (after a reboot the session is
usually gone too, and the conductor starts a new one). Without zellij there is no conductor at all. A
session started without the 0.8.0 hooks has no record, and the conductor
leaves it alone and says so.

**Switch it off** with `conductor_wake: off`, or stop it for a while with a
hold. Remove pending one-shots with
`systemctl --user stop 'squad-wake-*.timer'`.

**Roll back.** To return to the behaviour before 0.8.0:

1. Switch waking off: set `conductor_wake: off` in `.claude/squad.local.md`,
   or set a hold with `squad.sh hold "rolling back"` if you want nothing
   started either.
2. Cancel pending timers: `systemctl --user stop 'squad-wake-*.timer'`, then
   check `systemctl --user list-timers 'squad-wake-*'` lists none.
3. Reinstall the previous version from its tag: in a clone of this
   repository, `git checkout v0.7.0` and `./install.sh claude-code`, which
   points the marketplace at that checkout and installs the plugin from it;
   repeat `claude plugin install squad@squad --scope project` in each project
   that installed it at project scope. Start a new harness session so the old
   hooks run. The 0.7.0 conductor ignores the
   activity records; you may delete `<scratch_root>/conductor-sessions/` and
   `<scratch_root>/conductor.wakes`. Release any hold you set in step 1 with
   `squad.sh release` or by removing `<scratch_root>/conductor.hold`.

## Board chat

From 0.9.0 the main Project Manager session can talk to you as a senior product
manager talks to a board member. With `board_chat: on`, you see a message only
when its first word is a label: DECISION, WARNING, DONE, STATUS or ANSWER. The
PM's other text is hidden from the screen and kept in a work log under
`<scratch_root>/board-chat/log/`, which the hooks write and hand back to the PM
at session start and after compaction. For example, "Review passed on the export
piece; merging next" stays in the log, while "DONE: Customers can now download
their invoices as PDF" shows.

It is off by default. `/squad:init` proposes it for a new project; switch an
existing one with `squad board-chat on` and start the PM again with `squad
start`, which passes the rule as part of its system prompt. `squad board-chat
off` stops the hiding at once. `squad log` prints the work log, and
`squad doctor` checks the `jq` and `flock` it needs.

It covers only the PM session that `squad start` launched, never a session you
open by hand, a subagent or Codex. The [board chat guide](board-chat.md)
describes the rule, the hooks, the settings and what it cannot guarantee.

**Roll back.** Run `squad board-chat off` in the project and start the PM again.
To return to 0.8.0 as well, reinstall from the `v0.8.0` tag as described above;
you may delete `<scratch_root>/board-chat/`.
