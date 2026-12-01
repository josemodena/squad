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
little after the reset. No wake is sent before it. The reset time comes from the
first of these that has it:

1. the hook's own input: `StopFailure` carries `error: rate_limit` and the
   rendered notice in `last_assistant_message`;
2. the session transcript: the harness's API-error entry carries a structured
   reset time, and a failed agent's notice quotes the limit text
   (`You've hit your 5-hour limit · resets 5am (UTC)`); 12- and 24-hour times,
   weekdays, dates and named time zones are read, and a time already past
   means the next day;
3. the status-line usage reading the quota command uses: its `five_hour` and
   `seven_day` windows carry `resets_at`.

When the timer fires it types the resume message once, if the session is idle.
If a turn is running or a dialog is open it defers ten minutes, up to six
times. If the wake meets the limit again, the next reset is read and the next
one-shot scheduled, up to `conductor_wake_limit_repeats` times. The harness's
own automatic continue after a limit still works; the scheduled wake comes a
little after it and takes over whatever that continuation did not restart.

**The ten-minute tick is the backstop.** While the tab is alive, each tick
decides between a skip and a wake. It wakes only when all of these hold: no
one-shot is pending and no known reset is still ahead; no hold is in force;
the session's record shows no turn running and no dialog waiting; no
background task is still due to report back; the session has been idle for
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
tab. Before typing it reads the pane with `dump-screen --pane-id` and types only
when it sees an empty input box: not when the box holds typed text (a dimmed
suggestion counts as empty), not while a turn shows `esc to interrupt`, not
while the harness shows its own usage-limit wait, and not when no input box is
visible, which covers permission dialogs, question menus and a pane that has
fallen back to a shell. It cannot see keystrokes a person is about to type, so a
paste that lands in the same second as somebody's typing is possible; the
screen layout it reads is not a documented harness contract, and anything it
does not recognise stops the wake.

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
of the harness would not read it as a pipeline, redirection or variable. A
setting outside that set, or longer than 1,200 characters, stops every wake
and says so in the log. The board is read only to count items In progress.

**The hold.** A session that must wait for a person sets a hold:

```bash
squad.sh hold "waiting for the decider on #12"
squad.sh hold "release freeze" --until "2030-01-31 18:00 UTC"
squad.sh hold "back after lunch" --until "+2 hours"
squad.sh release
squad.sh settings     # shows the hold, if any
```

While a hold is in force the conductor neither starts, schedules, fires nor
wakes, and every tick logs `skip    hold: <reason> (until ...)`. A hold with an
end time lapses by itself. The hold is the file `<scratch_root>/conductor.hold`;
an empty file made by hand (`touch`) still works as a hold until it is removed.

**The log.** Every tick and every scheduled wake writes exactly one line to
`<scratch_root>/conductor.log`: `started`, `skip` with the reason, `timer`
with `scheduled wake at <time>, source <which>`, `wake` with `wake n of N` or
`scheduled wake after the ... limit reset`, or `failed`.

**Settings** (in `.claude/squad.local.md`, all optional):

| Setting | Default | Meaning |
| --- | --- | --- |
| `conductor_wake` | `on` | `off` switches waking off entirely; starting sessions is unchanged |
| `conductor_wake_after_minutes` | `[15, 30, 60, 120]` | Backstop steps: idle time before the first wake, then the wait before each further wake; the number of steps is the cap |
| `conductor_wake_after_reset_minutes` | `2` | How long after a usage-limit reset the one-shot fires |
| `conductor_wake_limit_repeats` | `3` | Scheduled wakes in a row that may meet the limit again before the tick takes over |
| `conductor_wake_message` | the text above | One line that replaces the text after the fixed first sentence |
| `conductor_session`, `conductor_tab` | `claude`, the Chief of Staff's name as a slug | The zellij session and tab the conductor watches |

**What it needs.** Zellij 0.44 or later (pane ids on `paste`, `send-keys`,
`dump-screen` and `list-panes`), and systemd user timers for the one-shot. To
keep a timer through a logout, enable lingering (`loginctl enable-linger`).
Without `systemd-run` the hook still records the reset time and the next tick
fires the wake once that time has come, up to ten minutes late. A transient
timer does not survive a reboot; after one, the session is gone too and the
conductor starts a new one. Without zellij there is no conductor at all. A
session started without the 0.8.0 hooks has no record, and the conductor
leaves it alone and says so.

**Switch it off** with `conductor_wake: off`, or stop it for a while with a
hold. Remove pending one-shots with
`systemctl --user stop 'squad-wake-*.timer'`.
