# Squad for Claude Code

Coordinate agreed GitHub work through five roles, native subagent notifications,
durable job records and independent review. This directory is a self-contained
Claude Code plugin; it does not need the Codex plugin.

Start in your project with `/squad:init`, then run `squad start`. With
`pm_sessions: two`, the default, you talk to a management session that reports in labelled
messages (DECISION, WARNING, DONE, STATUS, ANSWER) while a work session runs the
agents in another zellij tab; with `one`, a single PM does both. The launcher
selects the configured PM model and effort; loading a skill alone cannot do that.
Without the short CLI, use `bash <plugin-root>/scripts/start.sh`.

The [runtime reference](docs/runtime.md) ships with this plugin. Without the short
`squad` command, invoke the bundled scripts with
`bash <plugin-root>/scripts/squad.sh COMMAND` and
`bash <plugin-root>/scripts/gitw.sh COMMAND`.

Full [installation, requirements and tutorials](https://github.com/josemodena/squad/tree/main/docs)
are maintained in the repository. Linux is the supported runtime. Capacity-aware
dispatch needs a usage reading: install the bundled `scripts/usage-statusline`
as your Claude Code status line. Optional terminal recovery uses
systemd/Zellij and currently supports one project per OS user. Preserve deliberate
pauses across updates.
