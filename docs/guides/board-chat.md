# Board chat for the Project Manager (Claude Code)

Board chat makes the main Project Manager (PM) session talk to you the way a
senior product manager talks to a board member. You see a message only when it
needs you or tells you something you would expect to hear: a decision, a warning,
a result users can now use, a status, or an answer to your own message. Routine
activity, such as an agent's report or a retried test, goes into a work log you
can read when you want it.

It is off unless a project turns it on, and it applies only to Claude Code.

## The rule

The whole rule is one file, [`board-chat.md`](../../plugins/claude-code/squad/docs/board-chat.md)
in the Claude Code plugin. It is short on purpose: at most 2,500 characters, so
it can travel with every request. It defines five labels, the questions that
decide which one applies, and a form for each:

| Label | When |
| --- | --- |
| `DECISION` | Only you can do it: a decision, money, access or a sign-off |
| `WARNING` | A goal, date, budget, scope or quality is breached or forecast to be; or a security, confidentiality, legal or reputation matter |
| `DONE` | Users or the business can now do, show or sell something new |
| `STATUS` | The end-of-day summary, at most one each working day |
| `ANSWER` | A reply to your own message |

Text without a label is the PM's log. For example, "Review passed on the export
piece; merging next" is activity: once the work verb goes, no claim about what
anybody can now do remains. "DONE: Customers can now download their invoices as
PDF" is a result.

## How it reaches the PM

`squad start` launches the PM. When `board_chat` is `on`, the launcher passes the
rule file to Claude Code as part of the system prompt
(`--append-system-prompt-file`), so it survives compaction. The conductor's
relaunch goes through the same launcher, so it carries the rule as well.

The launcher also gives that session alone a `SQUAD_BOARD_STATE` variable naming
`<scratch_root>/board-chat/`. Every board hook checks it first and does nothing
when it is absent. A session you open by hand with `claude`, a subagent, another
project and a Codex session are all left alone.

At session start, resume, `/clear` and after compaction, a hook writes the mode
and the board settings into that directory. It then gives the PM one line on the
mode, every labelled message shown in the last seven days, and the newest hidden
entries, at most 9,000 characters in all. Before a compaction, a second hook asks
for the summary to keep the labelled messages, open decisions with their defaults
and the dates promised to you.

Claude Code records a conversation's system prompt on its first request and reuses
that record on resume until the conversation is compacted. So a resumed session
keeps the rule it started with; the hook's first lines name the rule file, so
the PM can read it when its system prompt lacks it.

## What is hidden

A display hook reads the first lines of every assistant message in that session
as they stream. The message shows only when its first word is one of the five
labels, in capitals; an opening `**` or `# ` is allowed. "Done. All green." is
not a label. The label must be the very first characters of the message: no
other emphasis marks, quote marks or list bullets before it, so `*DONE*`,
`> DONE` and `- DONE` all hide.

A labelled message is hidden as well when its first three lines carry an
internal reference (an issue number of three or more digits such as `#123`, a
pull request number such as `PR 12`, a commit hash, a branch such as
`fix/retry-export`, or a file path) or when a work verb follows the label, as in
"DONE: Merged the export" or "DONE - merged the export". Ordinals such as "our #1
priority" and word pairs such as "fix/workaround" are not references, and a web
address, with or without `https://`, is not read as a path. A `WARNING` is never
hidden by these checks: it always shows, and the check it failed is recorded in
the log so the PM can be told.

The first lines decide for the whole message, so it is never cut in half. Blank
lines streamed before the first words are hidden and do not decide.

Hiding changes the screen only. Claude, the transcript and the verbose view
(ctrl+o) keep the original text. When the hook fails or times out, or cannot
write a message to the work log, the text shows: a failure means noise, not
loss. Tool-call rows, permission prompts and dialogs are not assistant text, so
they stay visible.

A prompt hook records every prompt and where it came from: `auto` for a
background task's notification, a wake-up the PM scheduled (starting with
`[wake]`) or the conductor's wake, and `typed` for anything else. When board chat
is switched on while the session runs, the next prompt tells the PM.

## Switching it

```bash
squad board-chat on
squad board-chat off
squad board-chat status
```

`on` and `off` write `board_chat` in the project's settings file and the mode file
in the board state. A PM session started with board chat on follows the mode at
once; the rule in its system prompt changes at its next launch. A session started
with board chat off gets nothing until it is started again. `status` changes
nothing. It prints the setting, the mode file and where the work log is.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `board_chat` | `off` | `on` turns board chat on for the main PM |
| `board_status_time` | `17:30` | Local time for the end-of-day STATUS; `off` disables it |
| `board_quiet_days` | `2` | Working days without a shown message before an on-track note is asked |
| `board_log_days` | `30` | Days of work log kept |

## The work log

The log lives at `<scratch_root>/board-chat/log/YYYY-MM-DD.jsonl`, one file per
local day, outside the repository. Each line is one JSON record with a schema
version (`v`), a time in UTC (`ts`, `YYYY-MM-DDTHH:MM:SSZ`), a kind
(`prompt`, `message`, `turn`, `block`, `feedback` or `mode`), an origin (`typed`,
`auto` or `mixed`), whether it was shown (`visible`), its label, the check that
hid a labelled message or that a shown `WARNING` failed (`gate`: `identifier`
or `activity`) and its text, cut to
8,000 characters (4,000 for a prompt). Hooks write it, never the model's choice:
every message the display hook sees, shown or hidden, every prompt, and every
switch of the mode. Appends take a lock on the day's file, so two writers never
interleave a line. The session-start hook reads it back. It is not a backup: the
transcript stays the complete record.

To read it yourself:

```bash
squad log                  # today
squad log --since 2h       # the last two hours, across days
squad log --shown          # only what reached the screen
squad log --day 2026-01-05
```

Each entry is one line, `HH:MM kind origin: text`, with `shown LABEL` or
`hidden` after the origin for a message. Continuation lines are indented.

## Status

The rule, the launch, the switch, the settings, the read-back, hiding and the
work log are in place. The Stop hook that asks for a corrected or missing message
follows. Until it lands, an unlabelled reply to your own message stays hidden
without a corrective ANSWER: read it with `squad log`.
