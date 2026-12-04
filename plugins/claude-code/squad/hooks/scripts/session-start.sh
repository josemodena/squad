#!/usr/bin/env bash
# SessionStart: name the tab, then put the quota reading and the board in front
# of the session.
#
# It always prints a line beginning "quota:", even when there is no reading and
# even when there is no settings file, so that a session never opens blind and
# a missing reading is visible rather than silent. It never fails a session.
#
# Inside a multiplexer it also names this pane's own tab after the conductor's
# tab, which is how the conductor knows a session is alive. Naming the tab
# from here is deterministic; reading what a pane happens to be running is not.
set -uo pipefail

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
hook_input=""
[ -t 0 ] || hook_input="$(timeout 5 cat 2>/dev/null || true)"

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
SCRIPTS="$PLUGIN_ROOT/scripts"

# Direct meetings have their own identity and must not masquerade as the Administrator.
if [ -n "${SQUAD_MEETING_ID:-}" ]; then
  printf '%s' "$hook_input" | python3 "$SCRIPTS/meeting.py" _hook
  exit $?
fi

printf 'Squad session start\n\n'

# --- the quota --------------------------------------------------------------

quota_line=""
if [ -x "$SCRIPTS/claude-quota" ]; then
  quota_line="$("$SCRIPTS/claude-quota" 2>&1 || true)"
elif command -v claude-quota >/dev/null 2>&1; then
  quota_line="$(claude-quota 2>&1 || true)"
fi
quota_line="$(printf '%s' "$quota_line" | head -1)"
if [ -z "$quota_line" ]; then
  quota_line="unknown: no quota command could be run"
fi
printf 'quota: %s\n\n' "$quota_line"

# --- the settings ----------------------------------------------------------

settings=""
for candidate in "${SQUAD_SETTINGS:-}" "${CLAUDE_PROJECT_DIR:-}/.claude/squad.local.md" "$PWD/.claude/squad.local.md"; do
  [ -n "$candidate" ] || continue
  [ -r "$candidate" ] || continue
  settings="$candidate"
  break
done

if [ -z "$settings" ]; then
  printf 'board: this project has no .claude/squad.local.md yet. Run /squad:init to set it up.\n'
  exit 0
fi

# --- settings retired with board chat -----------------------------------------

# A project upgraded from 0.9.x may still set board_chat or board_log_days.
# They are ignored; one line says so and what replaces them. Python runs only
# when the file has such a line, and a failure prints nothing.
if grep -Eq '^(board_chat|board_log_days)[[:space:]]*:' "$settings" 2>/dev/null; then
  notice="$(SQUAD_SETTINGS="$settings" timeout 10 python3 "$SCRIPTS/pm_sessions.py" _retired </dev/null 2>/dev/null || true)"
  [ -z "$notice" ] || printf '%s\n\n' "$notice"
fi

# --- a role squad start launched, a role started by hand, and the tab -------

# pm_sessions.py prints the role line only for the exact launch and session it
# recorded; a session that merely inherited the variables gets nothing, and a
# launched role's tab already has its name, so it is never renamed. Without a
# launched role, inside zellij: with pm_sessions two, a session in a role's
# tab gets that role's text; with one, the pane's own tab (by its id, never
# the focused tab) is named conductor_tab, which is how the conductor knows a
# session is alive. Any failure is ignored: session-end.sh gives the tab its
# default name back.
if [ -n "${SQUAD_PM_ROLE:-}" ] || { [ -n "${ZELLIJ:-}" ] && command -v zellij >/dev/null 2>&1; }; then
  role_line="$(printf '%s' "$hook_input" | SQUAD_SETTINGS="$settings" timeout 20 python3 "$SCRIPTS/pm_sessions.py" _hook 2>/dev/null || true)"
  [ -z "$role_line" ] || printf '%s\n\n' "$role_line"
fi

# --- the board ------------------------------------------------------------

board="$(bash "$SCRIPTS/squad.sh" board 2>&1 || true)"
if [ -z "$board" ]; then
  printf 'board: could not be read.\n'
else
  printf 'board:\n%s\n' "$board"
fi
recovery="$(bash "$SCRIPTS/runtime.sh" recover 2>/dev/null || true)"
[ -z "$recovery" ] || printf '\nruntime recovery: %s\n' "$recovery"
exit 0
