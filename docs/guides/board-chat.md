# Board chat for the Project Manager (Claude Code)

Board chat makes the main Project Manager (PM) session talk to you the way a
senior product manager talks to a board member. You see a message only when it
needs you or tells you something you would expect to hear: a decision, a warning,
a result users can now use, a status, or an answer to your own message. Routine
activity, such as an agent's report or a retried test, goes into a work log you
can read when you want it.

It is off unless a project turns it on, and it applies only to Claude Code.
`/squad:init` proposes it for a new project; an existing project stays off until
you run `squad board-chat on`. It needs `jq` and `flock` (from util-linux) on the
machine; `squad doctor` checks both when board chat is on.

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
`<scratch_root>/board-chat/`.

A PM you start by hand counts too: `claude` or `claude --resume` typed in the
conductor's own tab (`conductor_tab` in the zellij session `conductor_session`),
in a project with board chat on. Its session-start hook recognises it there (an
interactive session, not a headless `claude -p`, not a legacy meeting), records
its session id under `~/.local/state/squad/board-sessions/`, and the other board
hooks then act for it. No system prompt carries the rule for such a session, so
the session-start hook gives the whole rule instead, and again after every
compaction.

Every other session is left alone: one in another tab or another zellij session,
a headless run, a subagent, another project and a Codex session.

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
hidden by these checks: it always shows, the check it failed is recorded in the
log, and the PM gets a note about it at its next turn (see below).

The first lines decide for the whole message, so it is never cut in half. Blank
lines streamed before the first words are hidden and do not decide.

Claude Code writes its own errors as assistant text. A message that starts with
one of these always shows, whatever its label, and is logged with the gate
`harness`: `API Error`, `Not logged in`, `Invalid API key`, `OAuth token`,
`Prompt is too long`, `Credit balance is too low`, `Request timed out`,
`You've hit your`, `You've reached your`, `You're out of usage` and
`Claude AI usage limit`. That covers a missing sign-in, a bad key, usage and
rate limits, server errors, a prompt that is too long and low credit. A model
that imitates one only shows more. Such a message is not the PM's reply: it
counts for no check and does not end a quiet spell.

Hiding changes the screen only. Claude, the transcript and the verbose view
(ctrl+o) keep the original text. When the hook fails or times out, or cannot
write a message to the work log, the text shows: a failure means noise, not
loss. Tool-call rows, permission prompts and dialogs are not assistant text, so
they stay visible.

A prompt hook records every prompt and where it came from: `auto` for a
background task's notification, a wake-up the PM scheduled (starting with
`[wake]`) or the conductor's wake, and `typed` for anything else. When board chat
is switched on while the session runs, the next prompt tells the PM. The same
hook hands the PM, once, the notes the Stop hook left at the end of the last turn.

## When a turn ends

A Stop hook closes every turn of the PM session. It writes a `turn` record with
the final message, unless the display hook logged that message already. Shown
text cannot be taken back, so the hook asks the PM to continue only where
something would otherwise be lost: at most once per turn, and never while the
harness is already continuing for a Stop hook. The first case that applies wins:

1. A DECISION or ANSWER was hidden by a check (an internal reference or a work
   verb at its opening) and not sent again under the same label: send it again.
2. You typed and nothing was shown: reply under ANSWER, or end with `ok` if the
   prompt was not yours. A prompt that matches one of the session's scheduled
   prompts does not count as yours.
3. An agent's turn showed nothing and its hidden last message names an exception
   cue: wording addressed to you, such as "need your approval", "need a
   decision", "can you", "should I", "waiting on you" or "the Decider must"; the
   word "decider" on its own (but not a label such as `action-for-decider`); or
   one of a few forecast and exposure words, such as "at risk", "will miss",
   "exposed", "leaked" or "overrun". Label it if you must know, otherwise end
   with `ok`. Routine words such as "approved" or "security review passed" are
   not cues.
4. A DONE or STATUS was hidden by a check: rewrite it as what users can now do, or
   end with `ok`.
5. The end-of-day STATUS is due: on a working day after `board_status_time`, when
   that day's log shows activity and no STATUS was shown since that time. A day
   that ended before the time is asked for at the first turns of the next working
   day, dated for the day it covers. After `board_quiet_days` working days with
   activity and nothing shown, a one-line on-track STATUS is asked instead. At most
   one of the two is asked each day.

For example, you ask "Is Friday still on?" and the PM answers "Yes, it holds"
without a label. The answer is hidden, so the hook asks for it again once, and you
see "ANSWER: Yes, Friday 4 December holds."

Each block is a `block` record in the log, with the case in `gate`. Checks on a
message that was shown cannot block. They become notes for the PM's next turn and
a `feedback` record: a WARNING that failed a check, a first sentence over 25
words, a DONE or STATUS over 120 words or a DECISION or WARNING over 180, internal
references or work verbs further down, a DECISION or WARNING without an ask,
effort without a budget, a repeat of a message shown today, and a second DONE or
STATUS in a day. The PM applies them silently: no case or note asks it to account
for its own slips. With board chat on, the unsaved-work warning at the end of a
turn also goes to the PM as a note instead of onto your screen.

On any failure, such as a missing `jq` or unreadable state, the hook blocks
nothing and the turn ends, so an unlabelled reply to you can stay hidden; `squad
log` still has it. The other way is the prompt id the hooks share: if the Stop
hook gets none, it never blocks, and if it gets a different one from the prompt
and display hooks, it cannot see what the turn hid and asks once for a reply on
every turn instead.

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
nothing. It prints the setting, the mode file and where the work log is, and
then every Claude Code session running in the project with whether its board
hooks act for it: `ACTIVE` (launched by `squad start`, or recognised in the PM's
tab and recorded by its hooks) or `NOT ACTIVE`, with where it runs and how to
start it so that they do. A session that started before this check existed, in
another tab, or outside zellij shows its text as written; `status` says so.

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
(`prompt`, `message`, `turn`, `block`, `feedback`, `failure` or `mode`), an
origin (`typed`, `auto` or `mixed`), whether it was shown (`visible`), its label,
the check that hid a labelled message or that a shown `WARNING` failed (`gate`:
`identifier` or `activity`; `harness` for a harness message that showed; the
error kind for a `failure`) and its text, cut to 8,000 characters (4,000 for a prompt). Hooks
write it, never the model's choice: every message the display hook sees, shown or
hidden, every prompt, every turn's end, every block and note of the Stop hook, and
every switch of the mode. Appends take a lock on the day's file, so two writers
never interleave a line. The session-start hook reads it back. When the shown
messages fill the read-back, it says that hidden entries were left out. It is not
a backup: the transcript stays the complete record.

The same session-start hook keeps the log tidy. It removes day files older than
`board_log_days` and the files an interrupted message or turn left in `turn/` and
`msg/` once they are a day old; today's files always stay. A start caused by a
compaction, which can fall inside a long turn, keeps the `turn/` and `msg/`
files; startup, resume and `/clear` prune them. A retention that is not
a whole number from 1 removes no day file. `housekeeping.sh` does the same, and
`--dry-run` lists what would go.

To read it yourself:

```bash
squad log                  # today
squad log --since 2h       # the last two hours, across days
squad log --shown          # only what reached the screen
squad log --day 2026-01-05
```

Each entry is one line, `HH:MM kind origin: text`, with `shown LABEL` or
`hidden` after the origin for a message, and `turn failed (kind)` for a turn
that ended on an API error. Continuation lines are indented.

## What it cannot guarantee

- Relevance is still the model's judgement. If the PM writes a material warning
  without a label in an agent's turn and no cue matches, it stays hidden: in the
  log, not on your screen.
- A trivial message with a label shows. Only the mechanical checks stop noise
  that carries a label, and shown text cannot be taken back.
- Tool-call rows, permission prompts, dialogs and harness notices are not
  assistant text, so no hook hides them. Expect quiet text, not an empty screen.
- Harness messages always show, but only those that start with a known prefix
  (see [what is hidden](#what-is-hidden)): a sign-in error, an invalid key or
  token, a usage or rate limit, an API error such as a 500 or an overload, a
  prompt that is too long, low credit and a timeout. A harness message worded
  differently is hidden like any unlabelled text, and stays in the work log.
- A turn that ends on such an error runs StopFailure, not Stop, so no corrective
  reply follows: nothing asks the PM to answer. A failure hook writes a
  `failure` record with the error kind, and `squad log` and the next session's
  read-back say the turn failed. Send the prompt again once the error is cleared.
  A headless run (`claude -p`) exits as soon as the turn fails and stops its
  hooks, so the failure hook hands its write to a process of its own (`setsid`);
  without `setsid` it writes in place, and the record can be lost there.
- Only the PM on Claude Code is covered: a session started with `squad start`,
  or one started by hand in the conductor's tab. A session you open elsewhere,
  a subagent and Codex get nothing. A session first recorded in the
  conductor's tab and later resumed in another tab, outside zellij or
  headless is forgotten at that start; only a tab zellij could not read
  keeps the record. A session already running when the plugin
  is updated keeps the hooks it started with; start it again.
- In an interactive session the harness can run the Stop hook while the
  display hook is still handling the last message. The Stop hook waits up to
  3.5 seconds, longer than the display hook's own 3-second limit, for the
  display hook to log it; a shown ANSWER is not read as no reply.
- The rule travels in the system prompt set at launch. Switching board chat on
  or off changes that prompt only at the next start; until then the hooks
  follow the switch and the next prompt tells the PM.
- Hidden text stays in the transcript and in the verbose view (ctrl+o). Hiding
  is for the screen, not for confidentiality.
- When a hook fails, the text shows (noise, not loss), except the Stop hook:
  if it fails, an unlabelled reply to you can stay hidden; `squad log` has it.
- A turn's origin is read from the prompt's shape. A changed notification format
  makes agent turns look typed: one extra `ok` continuation each, visible as
  `block` records.

## Checking it by hand

The fixture tests run every hook against hand-built inputs. Before a release,
check the harness itself in a throwaway project with the plugin loaded from a
checkout (`claude --plugin-dir`), an isolated configuration directory, and the
cheapest model or a local stand-in for the model API (`ANTHROPIC_BASE_URL`)
that returns fixed replies; a stand-in tests the hooks, not a model's labels:

1. The rule reaches the session: the request's system prompt carries it.
2. An unlabelled reply to a typed prompt is hidden, and the Stop hook forces
   exactly one labelled ANSWER, which shows.
3. A labelled DONE shows and is not blocked.
4. The prompt, display and Stop hooks see the same prompt id, and the work log
   has every prompt, message, turn and block.
5. The session-start read-back appears at startup, resume and after `/compact`,
   and the compaction request carries the PreCompact steer.
6. After `squad board-chat off` an unlabelled reply shows and nothing blocks;
   `on` restores hiding.
7. A stand-in that answers with an error (a 429, a 500) or no sign-in: the
   harness message shows, and the log has a `failure` record with its kind.

These need an interactive session, because headless runs print one batch per
message and have no screen: what a hidden message leaves on screen, a long
message streamed in several batches, the verbose view (ctrl+o), a background
agent's report, and a real scheduled wake or end-of-day STATUS.
