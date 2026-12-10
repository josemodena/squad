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

## What the agents can do (read before step 1)

Squad starts ordinary Claude Code sessions on your machine, under your own
accounts. Know what that allows before you start one.

- **They act as you.** The work session, its Engineers and its Reviewers run
  shell commands, edit files, push branches, open pull requests and merge them
  to `main`, all with your Git and GitHub identity. Squad does not narrow what
  Claude Code allows them. The only gate on the server side is your
  repository's branch protection on GitHub: protect `main` there if you want a
  person to approve each merge.
- **The permission mode sets how far they go alone.** The work session starts
  in the mode `work_permission_mode` names in `.claude/squad.local.md`; unset,
  it gets your own Claude Code default. A narrow mode (`default`,
  `acceptEdits`) makes the agents stop and wait for your approval in the `lead`
  tab, so nothing moves while you are away. A wide one (`auto`, or
  `bypassPermissions`) lets them work unattended, with all the reach in the
  first point. [Step 7](#7-watch-the-first-piece-the-rest-of-the-hour-or-later)
  says which to choose. The management session, the one you talk to, starts in
  `default` with a short allow-list of its own (`management_permission_mode`).
- **Other devices can reach the management session.** With
  `pm_remote_control: on`, the default, it starts with Claude Code's Remote
  Control: any device signed in to your Claude account can read it and type
  into it from the Claude app. With `pm_push: on`, also the default, it sends
  push notifications to those devices. To turn either off, write
  `pm_remote_control: off` or `pm_push: off` in `.claude/squad.local.md`
  before `squad start`. With push off, alerts become comments on the sprint
  issue instead (on a public repository only if you also set
  `alert_public_repository: allow`, because the comment is public).
- **They carry your connectors unless you say otherwise.** By default
  launched sessions load whatever your Claude account and settings connect:
  claude.ai connectors and MCP servers, for example mail, a calendar or file
  storage. Squad adds none. To keep the agents away from the connectors on
  your claude.ai account, write `pm_connectors: work-off` in
  `.claude/squad.local.md` before `squad start`: the work session, where the
  agents run, then starts without them, and so do its subagents. With
  `pm_connectors: off` the management session starts without them too. This
  applies to every start, including a restart by `squad start` or the
  conductor, and leaves your other Claude Code sessions as they are. A
  change takes effect when each session next starts: a session already
  running keeps what it started with until then.
  `squad status` and `squad doctor` show it. MCP servers you added yourself
  are not claude.ai connectors and still load: type `/mcp` in Claude Code to
  see what is connected, and turn off what the agents should not touch with
  Claude Code's own controls.

## 1. Sign in to GitHub (2 minutes)

```bash
gh auth login
gh auth refresh -s project
```

The second command grants access to GitHub Projects, where the board lives.
Sign in first: until you do, the check in the next step prints
`FAIL GitHub CLI authentication`.

## 2. Install Squad (5 minutes)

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
every `FAIL` line before going on. Three other lines are expected at this
point:

```text
NEXT project settings: invoke the Squad init skill in your harness
NOTE Claude quota needs a separate usage collector; see docs/reference/configuration.md
NOTE Model access, GitHub Project write permissions and live worker notifications need a project smoke test.
```

The first goes away in step 3 and the usage collector is step 4. The last is a
reminder that only a real run proves those three things.

[Installation, updates and removal](installation.md) covers fixed releases,
updates and the marketplace-only route.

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
- the weekly turnover day and hour, the hour in UTC (`sprint_day` and
  `sprint_hour_utc`; the template says Saturday, 17:00 UTC), matching your
  subscription's weekly reset;
- the quota: the share of your weekly limit to spend per day, and a cap for
  the week (see the defaults below);
- whether you want one Project Manager conversation or two. Answer **two**:
  one you talk to, which writes only labelled messages, and one that runs the
  work. With one, you talk to the same chat that runs the agents.

*Next release:* two conversations become the default then; until that release,
answer two here or set `pm_sessions: two` in `.claude/squad.local.md`.

It then writes `.claude/squad.local.md` and creates, on GitHub, the labels, the
board fields and columns (Backlog, This sprint, In progress, In review, Blocked,
Done), the issue templates and an `AGENTS.md` stub. It ends by printing the
board, which is empty. An empty board is a pass.

**What it will spend by default.** The template lets the project use up to
14% of your weekly limit a day (`quota_daily_percent: 14`) and stops starting
new work at 85% of the week (`quota_weekly_cap_percent: 85`). A share you do
not use carries forward within the week: on the third day of your weekly
window the project may have used up to 42%. The days count from the start of
that window, as the usage reading in step 4 reports it. When the cap or the
day's share is reached, work already running finishes and no new piece starts.
Pick lower numbers for a first week, for example 5 and 30.

**Choose the work session's permission mode now**, before step 5. Step 7 says
which and why.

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

**Give Squad a usage reading.** Claude Code passes your subscription's usage to
your status line command, and Squad ships a status line command that writes it
where `squad quota` reads it. Add this to `~/.claude/settings.json`, with
`/path/to/squad` replaced by the checkout from step 2:

```json
{
  "statusLine": {
    "type": "command",
    "command": "python3 /path/to/squad/plugins/claude-code/squad/scripts/usage-statusline"
  }
}
```

Your status line then shows `week 41% | 5h 24%` (illustrative figures), and
each update writes `~/.cache/claude-code/usage.json`. If you already have a
status line script, keep it and add one line that passes the same input on,
where `$input` is the JSON your script read from standard input:

```bash
printf '%s' "$input" | python3 /path/to/squad/plugins/claude-code/squad/scripts/usage-statusline --quiet
```

The figures arrive only after a session's first reply, so send any message in
a Claude Code session, then run `squad quota` again until it says `run`. The
file's shape is in [Claude usage data](../reference/configuration.md#claude-usage-data).

If it still says:

- **`missing`**: no reading has been written yet. Check that the status line
  shows `week N%`. If it shows `squad: no usage reading yet`, that session has
  had no reply yet, or you are signed in with an API key: Claude Code passes
  usage limits only to claude.ai subscribers.
- **`stale`**: the reading is over an hour old, or your weekly window has
  reset since it was taken. The file only updates while a Claude Code session
  is working, so send a message in any session. After a long quiet spell,
  unattended restarts wait for the same thing.

Never write the file by hand: made-up figures would let Squad spend past your
real limit.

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
starts on the agreed pieces, as long as its permission mode lets it.

**The permission mode the work session needs.** To work while you are away,
the work session needs a mode that runs shell commands, pushes and merges
without asking:

- **`auto`** (recommended). Claude Code lets everything run, while its own
  background check blocks actions it judges risky, such as a force push or
  piping a download into a shell. It needs a model that supports auto mode.
- **`bypassPermissions`** skips every check. Claude Code's documentation says
  to use it only in an isolated machine, such as a container or a virtual
  machine. Squad asks you to accept its prompt once: `squad start` says how.
- **`default`** or **`acceptEdits`** ask you before each shell command, so
  the work stops at the first one.

Set it in `.claude/squad.local.md`, then restart the sessions with
`squad stop` and `squad start`:

```yaml
work_permission_mode: auto
```

Unset, the work session gets your own Claude Code default. Since Claude Code
2.1.283 that is `auto` for terminal sessions unless your settings name another.
`squad status` prints each session's mode and where it came from, for example
`mode auto from work_permission_mode`.

**When the mode is too narrow**, the board stays at **This sprint**, nothing
reaches **In progress**, and the `lead` tab shows a Claude Code permission
question waiting for an answer. Answer it once if you like, then set the mode
as above. Auto mode can also stop and ask: after it blocks several actions in
a row, Claude Code goes back to asking, in the same tab.

You do not need to watch, but the first time it helps to see the loop:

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
