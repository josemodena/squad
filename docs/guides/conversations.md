# Talking to the Project Manager

On Claude Code the Project Manager runs as two conversations, each in its own
zellij tab. You talk to one. The other does the work. This page explains how
they split the job, what the labels mean and how to start, stop and recover
them. On Codex there is one conversation; see [Squad on Codex](codex.md).

Two conversations are the default (`pm_sessions: two`). To keep one, set
`pm_sessions: one` in `.claude/squad.local.md`; see
[one conversation instead of two](#one-conversation-instead-of-two).

## The two conversations

| | Management session | Work session |
| --- | --- | --- |
| Tab | `board` (setting `management_tab`) | `lead` (setting `conductor_tab`) |
| Who talks to it | You | The management session, by message |
| What it does | Answers you, runs planning and retrospectives, sends alerts | Starts agents, reviews, merges, keeps the board |
| How it writes | Labelled messages only | Whatever the work needs; nobody has to read it |
| Permission mode | `default` (setting `management_permission_mode`) | Your own default (setting `work_permission_mode`) |
| Woken by the conductor | Never; reopened if it closes | Yes, when idle with work In progress |

`squad start` opens both in the zellij session `claude` (setting
`conductor_session`), opens the work tab first and leaves you on `board`. A
fresh management session greets you with one ANSWER line.

You may read the work tab whenever you like. You do not have to. Its chat is a
work log: agent reports, test runs, merges.

## The labels

Every message the management session writes opens with one of five labels. The
rule lives in that session's role text, and it picks the label by asking, in
order, which of these is true first.

| Label | When | Example (illustrative) |
| --- | --- | --- |
| DECISION | Only you can do it: a decision, money, access, a sign-off | "DECISION by 9 Dec: buy the bank API key or drop the export? I recommend buying it." |
| WARNING | A goal, date, budget, scope or quality is breached or forecast to be; or security, confidential data, legal or reputation | "WARNING: the export may miss 12 Dec by two days. Cause: the bank sandbox is down." |
| DONE | Users can now do something new | "DONE: Customers can now download their invoices as PDF." |
| STATUS | Something you would expect to be told; also once each working day | "STATUS 5 Dec: invoicing is on track for 12 Dec. Need from you: nothing." |
| ANSWER | A reply to your own message | "ANSWER: Two pieces are merged; the third is in review." |

Each message leads with its point in 25 words or fewer and stands alone, with
absolute dates. It carries no issue numbers, branches or tool names, and ends
with what it needs from you. DONE and STATUS stay under 120 words; DECISION and
WARNING under 180. A message that needs nothing from you may be a single `·`.

The labels are a rule the model follows, not a filter. Nothing is hidden, so a
slip shows. See [known limitations](../reference/limitations.md).

## What you can ask

Type in the `board` tab as you would to a person.

- "What is the state of the invoicing goal?" You get an ANSWER, from the
  board and the work session's briefing when it is under two hours old.
  Otherwise the management session asks the work session and says so.
- "Let's plan the sprint." This runs the planning conversation; see below.
- "From now on, never merge on Fridays." The management session passes it to
  the work session as your instruction and saves standing feedback to memory.

The management session may not start agents, build, review, merge or change
the board. It passes those requests to the work session.

## Daily STATUS and quiet days

On working days (Monday to Friday, local time) the work session is asked for a
STATUS after 17:30 (setting `status_time`), once a day. When nothing for you
has gone out for two working days (setting `quiet_days`), it is asked for a
one-line STATUS. Both reach you through the management session.

## On your phone

With `pm_remote_control: on` (the default) the management session starts with
Claude Code's Remote Control, so you can continue it from the Claude app. With
`pm_push: on` (the default) it calls Claude Code's push notification once for
each DECISION or WARNING. If the push is not sent, it posts the alert as a
comment on the running sprint issue with `squad alert`, so GitHub can notify
you instead. `squad alert` refuses a public repository unless you set
`alert_public_repository: allow`. Set either setting to `off` to turn the
feature off.

## Planning and retrospectives

Both happen in the `board` tab, with you. Say "Let's plan the sprint" or type
`/squad:plan`; for the retrospective, "Let's do the retro" or `/squad:retro`.
While the conversation is open, the management session may make the board
changes those skills need: write the one sprint or retrospective issue, move
pieces into or out of This sprint, and create the issues for actions only you
can take. The work session carries on with agreed work and leaves sprint scope
alone until the conversation closes.

## How messages travel

The two sessions talk through Claude Code's messages between sessions, with a
tracked relay behind them. Every message is written to the relay with an id
before it is sent and acknowledged after the receiver has acted on it. A
message not acknowledged after 30 minutes is resent, twice at most. A DECISION
or WARNING still unacknowledged after both resends becomes a `squad alert` on
the sprint issue. A repeat of a message already seen reaches you once.

`squad relay list --unacked` shows what is still in flight. The
[configuration reference](../reference/configuration.md#hooks-and-the-relay)
has the details.

## Start, stop and recover

```bash
squad start              # open what is missing and take you to the board tab
squad start --background # open what is missing without moving you
squad status             # one line per conversation on stderr, then JSON
squad stop               # hold the conductor and close both tabs
squad doctor             # check versions, zellij, names and records
```

- **From a plain terminal**, `squad start` creates or brings back the zellij
  session and attaches you to it. From inside another zellij session it tells
  you how to detach first.
- **On the first run in a folder**, Claude Code asks whether you trust it.
  Answer in the `board` tab: choose "Yes, I trust this folder". The work tab
  waits up to 30 minutes for that answer.
- **After a crash or a reboot**, run `squad start`. Each conversation resumes
  with its history. A conversation is live while its recorded process runs,
  whatever its tab is called.
- **`squad stop`** sets a conductor hold, so nothing reopens the tabs, and
  closes both conversations. They stay resumable. It refuses while the work
  session is mid-turn or has a background agent due, unless you add `--force`;
  it never cuts a turn in the management session. `squad start` releases the
  hold.
- **If you close the `board` tab yourself** (`/exit`) while the conductor is
  installed, it reopens the tab at its next check. Use `squad stop` to keep it
  closed.
- **If `squad start` refuses** because a tab is ambiguous (two tabs of a role's
  name, or an old tab it cannot tie to a process), inspect the tabs, then run
  `squad start --repair`.
- **If a conversation was started by hand** in a role's tab (typing `claude`
  there), it gets the role text and a warning, but messages to it may be lost.
  Type `/exit` there and run `squad start`.

Squad names each conversation's permission mode in that conversation's own
settings, so Claude Code does not stop on its offer to make auto mode your
default; your own settings stay as they are. If that offer ever shows in a
Squad tab, choose "No, keep ..." to keep your current default. With
`work_permission_mode: bypassPermissions`, run
`claude --permission-mode bypassPermissions` once in the project folder and
accept, or `squad start` refuses and says so.

## One conversation instead of two

With `pm_sessions: one` the Project Manager runs alone in the `lead` tab. You
talk to it there; it plans, runs the agents and answers you in the same chat.
There are no labels and no daily STATUS. The conductor wakes it like the work
session. Choose this when you prefer to watch the work as it happens.
