# How Squad works

Squad runs a small software team of AI agents under one person: you, the
Decider. You agree what gets built. The team builds it, checks it and tells you
what changed. This page explains the six ideas behind that, one paragraph each,
with a link to the full guide.

## The roles

Five roles share the work, and each has a written job description. The
**Project Manager** plans with you, keeps the board and runs everyone else; it
never writes the code itself. The **Architect** designs a piece when it needs a
design, and the **Architecture Reviewer** checks that design before anyone
builds it. The **Engineer** builds a piece with tests first, on its own branch.
The **Engineering Reviewer**, a different agent, checks the result. Each role
runs on the model you choose: by default Fable for planning, design and design
review, and Opus for building and code review. You are the only one who agrees
scope, money and dates.
[Role job descriptions](roles/README.md).

## The two conversations and the labels

On Claude Code the Project Manager is two conversations in two zellij tabs. You
talk to the **management session** in the `board` tab. It writes to you only in
five labels: DECISION (only you can decide), WARNING (a date, budget or scope is
at risk), DONE (users can do something new), STATUS (where things stand) and
ANSWER (a reply to you). The **work session** in the other tab runs the agents,
reviews and merges, and you never have to read it. The two pass messages
through a tracked relay, so a message that does not arrive is resent and, if
it matters, raised as an alert on GitHub. *Next release:* this becomes the
default then; until that release, set `pm_sessions: two`.
[Talking to the Project Manager](guides/conversations.md).

## The board

Everything agreed lives on a GitHub Project board, not in a chat. Each piece of
work is an issue whose body is its plan, under three headings: **Why** (the
reason, and what goes wrong without it), **What** (what it produces and leaves
out) and **How** (the approach and the acceptance test). A piece moves from
Backlog to This sprint to In progress, In review and Done. A sprint is one
week, planned with you in a conversation and written up as one issue. Nothing
is built until you agree it.
[The Squad method](guides/workflow.md) and
[configuration](reference/configuration.md#project-fields).

## The review cycle

Every change goes through the same cycle. The Engineer runs the tests and
checks before opening a pull request of about 400 non-test lines at most. One
Reviewer reviews it once, against the acceptance test, and marks each finding
**blocking** or **note**. Notes do not block. Blocking findings go to a fresh
Engineer, who fixes only those; the person merging checks that fix, with no
second review unless behaviour changes. The merge command refuses any head the
Reviewer did not pass.
[The review cycle](roles/review-cycle.md).

## The conductor

The conductor is an optional systemd timer that checks every ten minutes. When
the work session sits idle while pieces are In progress, it types a fixed
wake-up message into its tab. After a usage limit it schedules one wake for
just after the reset. It reopens a closed conversation after a crash or a
reboot, and it never starts a second one. A hold you set stops it completely,
and every decision it makes is one line in its log.
[Wake an idle session](guides/claude-code.md#wake-an-idle-session).

## Quota

You choose how much of your weekly subscription allowance the project may
spend: a share per day and a cap for the week (by default 14% a day and 85%
a week, with unused shares carried forward within the week). Before work starts, Squad reads
your current usage and gives a verdict: `run`, `suspend`, `stale` or
`missing`. Work starts only on `run`. You can lift the pacing for a while with
`squad policy --mode unrestricted --reason "..."`; that never lifts the
provider's own limits or a pause you set. On Claude Code, Squad reads the usage
from a file that its bundled status line command writes; see
[Claude usage data](reference/configuration.md#claude-usage-data).
