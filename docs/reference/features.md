# Features, platforms and default models

Squad ships two plugins from one repository: one for Claude Code and one for
Codex. This page compares them and lists the models each role uses by default.
Start with the [README](../../README.md) if you are new.

## Features and support

**Shared** means both plugins ship the feature. **Role workflow** means agents
must follow the supplied skills; it is not enforced by the harness itself.
**Optional** means additional setup is needed. Automated checks use isolated
fixtures; [live acceptance scenarios](../development/acceptance.md) remain
necessary for a particular harness/account combination.

| Feature | Codex | Claude Code |
| --- | --- | --- |
| Native plugin install and namespaced skills | Yes | Yes |
| Shared role descriptions, delegation and startup context | Yes | Yes |
| PM-owned resolution and user escalation | Shared workflow and request provenance checks | Shared workflow and request provenance checks |
| GitHub reply observation while agents are stopped | Optional conductor; bounded observer cadence | Optional conductor; ten-minute timer |
| Private, versioned decisions and PM-reviewed lessons | Shared CLI | Shared CLI |
| Five roles with configurable model assignments | Yes | Yes; also ships agent definitions |
| Read-only model upgrade discovery | Catalogue suggestions via `models --check-upgrades` | No automatic discovery; native alias verification |
| Planning, sprint review, forecasts and retrospectives | Shared role workflow | Shared role workflow |
| Owned blockers and continuation | Visible user requests, PM repairs, guarded claims | Visible user requests, PM repairs, guarded claims |
| Direct Project Manager conversations | Main Zellij session; explicit model/effort | Main Zellij session; explicit model/effort |
| A management session you talk to, reporting in labelled messages while the work runs in another | No | `pm_sessions: two` ([two conversations](../guides/conversations.md)); the default, `pm_sessions: one` for a single conversation |
| Conditional architecture and separate design review | Shared role workflow | Shared role workflow |
| Test-driven engineering and separate code review | Shared role workflow | Shared role workflow |
| Parallel native subagents | Yes; within harness limits | Yes; within harness limits |
| Completion delivered to the coordinating agent | Native notifications | Native background-agent notifications |
| Dispatch ready work without waiting for an unrelated batch | Project Manager workflow | Project Manager workflow |
| Shared board reads and fresh per-task claims | Yes | Yes |
| Grouped, backed-up field handoffs | Yes | Yes |
| Shared local API cooldowns and usage counters | Yes | Yes |
| GitHub Issues and Projects tracking | Shared CLI | Shared CLI |
| Task prerequisites using native blocked-by relationships | Shared CLI | Shared CLI |
| Responsible role, stage, agreement and design status | Shared Project fields | Agreement and design; Status is the state, Stage and role only with `job_runtime: on` |
| Priority, Needed by, forecast and estimates | Shared Project fields | Shared Project fields |
| Atomic job claims and duplicate-assignment protection | Shared local runtime | Off by default (`job_runtime: on`); In progress and In review cards are not dispatched again |
| Record actual worker and model identity | Yes; native thread/turn metadata too | Yes; native worker identity |
| Save tracked patch, untracked files, next step and test evidence | Shared checkpoint command | Off by default (`job_runtime: on`); pushed commits and the hand-over |
| Durable background-command logs and exit status | Shared CLI | Off by default (`job_runtime: on`) |
| Recover unfinished work and acknowledge handled results | Shared CLI | Shared CLI |
| Review exact PR head against current main | Shared CLI | Shared CLI |
| Guard merge against changes after review | Shared merge command | Shared merge command |
| Persist human pause and quota-policy overrides | Shared runtime | Shared runtime |
| Fresh subscription-usage reading | App Server rate-limit refresh | **Bundled status line collector, installed by you** |
| Handle short and weekly provider windows | Reads provider windows | Weekly and five-hour windows from the status line input |
| Resume after capacity reset | Optional systemd/App Server recovery | Optional systemd/Zellij recovery; fresh collector data required |
| External recovery check interval | 30 seconds | 10 minutes |
| Managed Project Manager session inspect/attach/rollover | App Server gateway | No equivalent gateway; terminal adapter |
| Reconcile ended native workers automatically | Exact Codex thread/turn records | Native inspection required before replacement |
| Recovery services for multiple projects | Per-project systemd instances | One legacy conductor per OS user |
| Idle-time and dispatch-delay measurements | Shared recorded observations | Off by default (`job_runtime: on`) |
| Model-free CLI for routine GitHub operations | Yes | Yes |
| Local Git-versioned board backups, isolated per project | Yes | Yes |
| Confirmed board restore with diff and interruption journal | Supported API fields/views; see limits | Supported API fields/views; see limits |
| Linux | Supported runtime target | Supported runtime target |
| macOS / native Windows | Not supported or validated | Not supported or validated |
| Windows with WSL2 | Untested Linux route; systemd needed for recovery | Untested Linux route; systemd needed for recovery |

These controls apply when using Squad's commands. They do not prevent a user or
agent from bypassing them with direct GitHub or shell operations. Protect the
repository's default branch separately if server-side enforcement is required.

Routine board reads are shared locally, and each claim checks its selected task
again before work starts. Grouped handoffs reduce backup reads; shared API
cooldowns prevent local workers from repeatedly retrying an exhausted budget.
These features work with free GitHub accounts. See
[GitHub API usage](../guides/github-api.md) for commands and limits.

## Default role models

| Role | Codex | Claude Code |
| --- | --- | --- |
| Project Manager | GPT-6-Astra (`gpt-6-astra`) | Fable 5.1 (`fable`) |
| Architect | GPT-6-Astra (`gpt-6-astra`) | Fable 5.1 (`fable`) |
| Engineer | GPT-6.1 Sol (`gpt-6.1-sol`) | Opus 5.5 (`opus`) |
| Architecture Reviewer | GPT-6-Astra (`gpt-6-astra`) | Fable 5.1 (`fable`) |
| Engineering Reviewer | GPT-6.1 Sol (`gpt-6.1-sol`) | Opus 5.5 (`opus`) |

**Sol Engineer and Engineering Reviewer always use medium effort.** The PM
defaults to high. `squad models --details` shows model and effort together.
The Administrator role was removed in 0.6.0; see the [upgrade guide](../guides/pm-migration.md).

These are configurable model assignments, not a claim of universal model availability
or a price ranking. Claude aliases can vary by provider or override; the versions
above describe the Anthropic defaults verified on 2026-09-22. Opus 5.5 requires
Claude Code 2.1.280 or later.

Run `squad models --check-upgrades` to check Codex catalogue upgrade suggestions
without changing settings or running agents. See [model updates](../guides/model-updates.md)
for safe upgrades and [configuration](configuration.md) for overrides.
