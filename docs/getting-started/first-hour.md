# Your first hour with Squad

This page takes you from nothing to a first planned sprint on Claude Code. Each
step says what to type and what you should see. Use a small repository and a
small first goal; the point of the first hour is to see the whole loop once.

New to the ideas? Read [how Squad works](../concepts.md) first. It takes five
minutes.

## Before you start (5 minutes)

You need:

- **Linux** with Bash 4+, Python 3.10+, Git, `jq`, `curl` and `flock`.
- **Claude Code**, signed in to a subscription. The default models need
  version 2.1.280 or later: check with `claude --version`.
- **The GitHub CLI** 2.46.0 or later, and a GitHub repository you can push to.
- **zellij** 0.44 or later. It holds the conversations in tabs, so they keep
  running when you close the terminal.
- **systemd user timers**, only if you want the conductor to wake and restore
  sessions for you.

[Requirements and permissions](requirements.md) has the details.

## 1. Install Squad (5 minutes)

```bash
git clone https://github.com/josemodena/squad.git
cd squad
./install.sh claude-code
export PATH="$HOME/.local/bin:$PATH"
squad --harness claude-code doctor
```

`--harness claude-code` picks the Claude Code plugin; Squad also has one for
Codex. The installer adds this checkout as a Claude Code plugin marketplace, installs
the `squad` plugin and links the `squad` command into `~/.local/bin`. Keep the
checkout where it is: the command runs from it. Add the `PATH` line to your
shell profile if `~/.local/bin` is not already on it.

**What you see.** `doctor` prints one line per check. `OK` lines are fine; fix
every `FAIL` line before going on. Two lines are expected at this point:

```text
NEXT project settings: invoke the Squad init skill in your harness
NOTE Claude quota needs a separate usage collector; see docs/reference/configuration.md
```

[Installation, updates and removal](installation.md) covers fixed releases,
updates and the marketplace-only route.

## 2. Sign in to GitHub (2 minutes)

```bash
gh auth login
gh auth refresh -s project
```

The second command grants access to GitHub Projects, where the board lives.

## 3. Set up your repository (10 minutes)

```bash
cd /path/to/your/repository
claude
```

In Claude Code, type:

```text
/squad:init
```

**What you see.** Claude asks its questions in one pass. Have these answers
ready, among others:

- the repository, as `owner/name`;
- the board: an existing GitHub Project number, or a new one it creates;
- the Decider: the person who agrees every plan; if you work alone, you;
- the models for the five roles: Project Manager, Architect, Architecture
  Reviewer, Engineer and Engineering Reviewer (the defaults are fine to start);
- the tracks: two or three streams of work, such as "App" and "Docs";
- the weekly turnover day and hour, matching your subscription's reset;
- the quota: the share of your weekly limit to spend per day, and a cap;
- whether you want one Project Manager conversation or two. Answer **two**:
  one you talk to, which writes only labelled messages, and one that runs the
  work. With one, you talk to the same chat that runs the agents.

*Next release:* two conversations become the default then; until that release,
answer two here or set `pm_sessions: two` in `.claude/squad.local.md`.

It then writes `.claude/squad.local.md` and creates, on GitHub, the labels, the
board fields and columns (Backlog, This sprint, In progress, In review, Blocked,
Done), the issue templates and an `AGENTS.md` stub. It ends by printing the
board, which is empty. An empty board is a pass.

Type `/exit` when it has finished. Then commit the shared files (the issue
templates and `AGENTS.md`) through your normal process. Keep
`.claude/squad.local.md` out of Git if anything in it should stay private.

## 4. Check from the terminal (3 minutes)

```bash
squad doctor
squad models
squad board
squad quota
```

- `doctor` now shows `OK project settings` and checks the two conversations.
- `models` lists the five roles and their models.
- `board` prints the empty board.
- `quota` prints a verdict: `run` (work may start), `suspend` (today's share
  or the weekly cap is used up; work waits), `stale` (the reading is over an
  hour old) or `missing` (no reading).

`missing: no usage reading yet` is likely on a new machine. Until you fix it,
the Project Manager can plan with you but holds every piece back as not ready.
This is the one step of the hour that needs a short script of your own.

Squad reads your weekly usage from `~/.cache/claude-code/usage.json`, a file it
does not create. Claude Code passes your usage limits to your status line
command, so a small status-line script can write the file each time it runs.
Keep it fresh: a reading older than an hour counts as `stale`. The file must
hold the current time and your weekly window, with Unix times in
seconds:

```json
{
  "captured_at": 1764950400,
  "seven_day": {"used_percentage": 25.0, "resets_at": 1765209600}
}
```

The figures above are an illustrative example, not a reading to copy: a made-up
file would let Squad spend past your real limit. The full contract, including
the short windows, is in
[Claude usage data](../reference/configuration.md#claude-usage-data). Run
`squad quota` again until it says `run`.

## 5. Start the Project Manager (2 minutes)

```bash
squad start
```

**What you see.** Squad creates a zellij session called `claude` and attaches
you to it. It has two tabs:

- `board`, the management session, where you are now and where you talk;
- `lead`, the work session, which runs the agents; you never have to read it.

The first time, Claude Code asks in the `board` tab whether you trust the
folder. Choose "Yes, I trust this folder". The work session waits for that
answer; you do not need to visit its tab.
Then the management session greets you in one line, starting `ANSWER:`, and
says that the work runs in the other tab.

To leave without stopping anything, detach from zellij (`Ctrl o`, then `d`).
Run `squad start` again to come back to the same session.

## 6. Plan your first sprint (20 minutes)

In the `board` tab, tell it what you want, in plain words:

```text
Let's plan the first sprint. The goal: customers can download their
invoices as PDF. Keep it to two or three small pieces.
```

**What you see.** A conversation, not a form. The Project Manager:

1. proposes a sprint goal in one sentence and how you will know it worked;
2. proposes pieces, each with a **Why** (the reason and what goes wrong
   without it), a **What** (what it produces and leaves out) and a **How**
   (the approach and the acceptance test, written before any work starts);
3. gives each piece an estimate as a share of your weekly limit, and the total
   against your cap;
4. asks you to agree, change or drop each piece.

Push back. Ask why a piece is needed, or ask for a smaller one. Nothing is
built until you agree.

When you agree, it writes one sprint issue, labelled `type:sprint`, and moves
the agreed pieces to **This sprint** on the board. Check it from another
terminal:

```bash
squad board
```

That is your first planned sprint.

## 7. Watch the first piece (the rest of the hour, or later)

Once planning closes, and while `squad quota` says `run`, the work session
starts on the agreed pieces. You do not need to watch, but the first time it
helps to see the loop:

- If a piece needs a design, an Architect writes it and an Architecture
  Reviewer checks it first.
- The piece moves to **In progress**; an Engineer works on its own branch and
  opens a pull request.
- The piece moves to **In review**; a different agent, the Engineering
  Reviewer, comments on the pull request with a line starting `Verdict:`.
- After a passing review the work session merges and moves the piece to
  **Done**. It does not ask you again: your agreement at planning covers it.
- In the `board` tab you get a DONE message when users can do something new,
  and a STATUS after 17:30 your local time on working days.

Ask the `board` tab "What is the state?" at any time.

## What to do next

- **Let it run unattended.** Install the conductor, which wakes an idle work
  session and reopens closed conversations. Do it after one full piece has
  gone through review:

  ```bash
  squad --harness claude-code doctor --recovery
  squad --harness claude-code conductor install --no-enable
  systemctl --user enable --now squad-conductor.timer
  ```

  Read [the Claude Code guide](../guides/claude-code.md) first. The conductor
  serves one project per Linux user: installing it for a second project
  replaces the first.
- **Pause.** `squad pause --reason "Reviewing the first sprint"` stops new
  work from starting; `squad resume --reason "..."` lifts it. Running agents
  finish what they are doing.
- **Stop for the day.** `squad stop` closes both conversations and holds the
  conductor; `squad start` brings them back with their history.
- **Use your phone.** The management session starts with Claude Code's Remote
  Control, so you can continue it from the Claude app. For each DECISION or
  WARNING it sends a push notification, or, if the push fails, a comment on
  the sprint issue that GitHub notifies you about.
- **Learn the labels.** [Talking to the Project Manager](../guides/conversations.md)
  explains DECISION, WARNING, DONE, STATUS and ANSWER, your phone, and
  planning and retrospectives.
- **When something looks wrong**, start with
  [troubleshooting](../guides/troubleshooting.md).
