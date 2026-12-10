#!/usr/bin/env bash
# SessionEnd: reset this pane's own tab to zellij's default name.
#
# session-start.sh renames the tab to the conductor's tab name, which is how
# the conductor knows a session is alive. `undo-rename-tab` resets the tab to
# zellij's default name; it does not restore a chosen name, so a tab renamed
# by hand before the session started is not given that name back. Undoing it
# here is what lets the conductor start the next one. It prints nothing and
# never fails a session.
#
# A session killed hard never reaches this hook, so the name stays. The
# conductor then sees a live session and skips, and the log says so. Rename
# the tab back by hand to let it start again.
set -uo pipefail

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
[ -t 0 ] || timeout 5 cat >/dev/null 2>&1 || true

# A meeting neither renames the Administrator tab nor posts its handover/commits its files.
# A role squad start launched never renamed its tab, so there is nothing to undo.
if [ -n "${SQUAD_MEETING_ID:-}" ] || [ -n "${SQUAD_PM_ROLE:-}" ]; then
  :
  exit 0
fi

[ -n "${ZELLIJ:-}" ] || exit 0
command -v zellij >/dev/null 2>&1 || exit 0

# The same guard as the rename: no settings, no Squad session, nothing to undo.
settings=""
for candidate in "${SQUAD_SETTINGS:-}" "${CLAUDE_PROJECT_DIR:-}/.claude/squad.local.md" "$PWD/.claude/squad.local.md"; do
  [ -n "$candidate" ] || continue
  [ -r "$candidate" ] || continue
  settings="$candidate"
  break
done
[ -n "$settings" ] || exit 0

# This pane's own tab, by its id: never the tab the Decider is looking at.
# With pm_sessions two nothing was renamed, so nothing is undone.
SCRIPTS="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}/scripts"
SQUAD_SETTINGS="$settings" timeout 10 python3 "$SCRIPTS/pm_sessions.py" _end </dev/null >/dev/null 2>&1 || true
exit 0
