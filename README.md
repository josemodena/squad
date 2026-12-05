# Squad

**Squad turns Claude Code into a small software team that you direct from one
calm conversation.**

You talk to a Project Manager. It plans with you, runs Engineers and Reviewers
in the background, keeps a GitHub board up to date and reports back in short,
labelled messages. You decide; the team does the rest.

[Your first hour](docs/getting-started/first-hour.md) ·
[How it works](docs/concepts.md) ·
[All documentation](docs/README.md) ·
[Releases](https://github.com/josemodena/squad/releases)

## The problem

One person can now direct several AI coding agents at once. In practice it
gets messy fast.

- **You drown in chatter.** Every agent narrates its work. The one line that
  needs your decision scrolls past between test logs.
- **You lose track of what was decided.** Agreements live in a chat that
  compacts, crashes or ends. Next week nobody remembers why.
- **You pay for idle hours.** A session hits its usage limit at 3pm and sits
  silent until you notice, long after the limit reset.
- **Work goes unreviewed.** The agent that wrote the code also says it works.
  Nobody else checks before it merges.

## What you get

- **A team, not a chatbot.** A Project Manager, an Architect, Engineers and two
  kinds of Reviewer, each with a written job description and its own model.
- **Only the messages that matter.** You talk to a management conversation that
  writes to you in five labels: DECISION, WARNING, DONE, STATUS and ANSWER. The
  noisy work runs in a second conversation you never have to read.
- **A record you can trust.** Every piece of work is a GitHub issue with a Why,
  a What and a How, agreed with you before anyone builds it. The board shows
  where everything stands.
- **A second pair of eyes on every change.** A different agent reviews each pull
  request against its agreed acceptance test. The merge command refuses a head
  that was not reviewed.
- **Work that restarts by itself.** An optional conductor wakes a session that
  stopped while work was in progress, for example just after a usage limit
  resets. It can also reopen closed conversations after a crash or a reboot.
- **Spending you set.** Squad can pace work to a share of your weekly allowance
  and stop at a cap you choose.

## A day with Squad

*Illustrative example.* You run a small invoicing app.

- **09:00.** You open the `board` tab, where you talk to the Project Manager,
  and type "Let's plan the week." It proposes four pieces, each with an
  acceptance test and an estimate as a share of your weekly limit. You drop
  one and agree the rest.
- **09:20.** You close the laptop. In the `lead` tab, the work session starts an
  Engineer on the first piece and a Reviewer as soon as the pull request opens.
- **13:10.** You open the conversation in the Claude app on your phone
  (Claude Code's Remote Control): "DONE: Customers can now download their
  invoices as PDF."
- **15:00.** The work session hits its five-hour limit. The conductor (an
  optional timer) wakes it a few minutes after the reset, and work carries on.
- **16:40.** A push notification arrives. "DECISION by 9 Dec: the bank export
  needs a paid API key. Option A, buy it (about 20 GBP a month). Option B,
  drop the export this sprint. I recommend A. If I hear nothing by 9 Dec, I
  will drop it."
- **17:30.** "STATUS 5 Dec: invoicing is on track for 12 Dec. Two of three
  pieces merged. Need from you: nothing."

You spent perhaps twenty minutes on it all day.

## Who it is for

Squad suits you if:

- you own a software product and want agents to build it while you decide what
  gets built;
- you have a week of related work, not a one-line fix;
- you are happy to work in the terminal on Linux, with GitHub as your tracker.

It is probably not for you if:

- you want to pair with one agent on one change (plain Claude Code is better);
- you need macOS or Windows (not supported);
- your team already runs a tracker and process that you cannot change.

## What it needs and what it costs

**It needs** Linux, [Claude Code](https://docs.claude.com/en/docs/claude-code)
signed in to a subscription, a GitHub repository with a GitHub Project board,
the GitHub CLI and [zellij](https://zellij.dev), the terminal multiplexer that
holds the conversations. The conductor also needs systemd user timers. The
[requirements page](docs/getting-started/requirements.md) has the full list.

**Be honest with yourself about the cost.**

- **It spends your allowance.** Several agents working in parallel use a
  subscription much faster than one chat does. Squad can pace that spending and
  stop at a cap, but it cannot raise your limits or guarantee lower costs.
  Every piece carries an estimate as a share of your weekly limit, and you see
  the sprint's total before you agree it.
- **You supply the usage reading.** Squad reads your weekly usage from a small
  JSON file, which your Claude Code status line can write. Squad does not ship
  that collector. Without the file the quota check says `missing` and holds
  every piece back as not ready. See
  [Claude usage data](docs/reference/configuration.md#claude-usage-data).
- **It is opinionated.** One week per sprint, one review per change, Why, What
  and How on every issue, and one named person, the Decider (you, if you work
  alone), who agrees every plan. Once you agree a plan, the team builds,
  reviews and merges it without asking again; protect your main branch on
  GitHub if you want a human gate as well. If those rules do not fit you,
  Squad will feel heavy.
- **It is early software.** Automated tests cover the scripts with fixtures.
  Some behaviour depends on Claude Code's screen layout, which can change in any
  release. See [known limitations](docs/reference/limitations.md).

## Quick start

```bash
git clone https://github.com/josemodena/squad.git
cd squad
./install.sh claude-code
export PATH="$HOME/.local/bin:$PATH"
squad --harness claude-code doctor
```

Then, in the repository you want the team to work on:

1. Start `claude` and type `/squad:init`. Answer its questions: the repository,
   the board, who decides, the models and the quota. When it asks how many
   Project Manager conversations you want, answer two: one you talk to, one
   that runs the work. *Next release:* two
   becomes the default then; until that release, `/squad:init` writes one
   unless you ask.
2. Give Squad a usage reading (see the cost section above). This is the one
   step that needs a short status-line script of your own; until it exists,
   Squad plans with you but starts no piece.
3. Run `squad start`. You land in the `board` tab, where the management
   session greets you in one ANSWER line.
4. Type "Let's plan the first sprint."

[Your first hour with Squad](docs/getting-started/first-hour.md) walks through
each step and shows what you should see.

## Where to go next

- [Your first hour with Squad](docs/getting-started/first-hour.md): from
  install to a first planned sprint.
- [How Squad works](docs/concepts.md): the roles, the two conversations, the
  board, the review cycle, the conductor and quota, one paragraph each.
- [Talking to the Project Manager](docs/guides/conversations.md): the labels,
  your phone, planning and retrospectives.
- [All documentation](docs/README.md), including the
  [CLI reference](docs/reference/cli.md) and
  [configuration](docs/reference/configuration.md).

Squad also ships a plugin for Codex. It shares the board, the roles and the
review cycle but keeps one Project Manager conversation and recovers through
its own App Server adapter. See [Squad on Codex](docs/guides/codex.md) and the
[feature comparison](docs/reference/features.md).

## Project status and contributing

Squad is early-stage, open source and maintained on a best-effort basis.
Contributions that improve portability, recovery and documentation are welcome.
Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the
[roadmap](docs/development/roadmap.md). Report a problem through the
[issue forms](https://github.com/josemodena/squad/issues/new/choose) and
sensitive findings through [SECURITY.md](SECURITY.md).

## Licence

Squad's original code and documentation are open source under the
[Apache License 2.0](LICENSE). See [licensing](docs/development/licensing.md)
for contribution terms and third-party components. Squad is an independent
community project, not an official OpenAI or Anthropic product.
