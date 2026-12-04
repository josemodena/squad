#!/usr/bin/env bash
# SessionStart: name the tab, then put the quota reading and the board in front
# of the session.
#
# It always prints a line beginning "quota:", even when there is no reading and
# even when there is no settings file, so that a session never opens blind and
# a missing reading is visible rather than silent. It never fails a session.
#
# Inside a multiplexer it also renames the current tab to the conductor's tab
# name, which is how the conductor knows a session is alive. Naming the tab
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

# --- a role squad start launched --------------------------------------------

# pm_sessions.py prints the role line only for the exact launch and session it
# recorded; a session that merely inherited the variables gets nothing. A
# launched role's tab already has its name, so it is never renamed here.
if [ -n "${SQUAD_PM_ROLE:-}" ]; then
  role_line="$(printf '%s' "$hook_input" | python3 "$SCRIPTS/pm_sessions.py" _hook 2>/dev/null || true)"
  [ -z "$role_line" ] || printf '%s\n\n' "$role_line"
fi

# --- the tab --------------------------------------------------------------

# Only inside a multiplexer, and only when the settings say what the tab is
# called. Any failure is ignored: a tab that cannot be renamed is a worse
# session, not a broken one. session-end.sh resets the tab to zellij's
# default name.
if [ -z "${SQUAD_PM_ROLE:-}" ] && [ -n "${ZELLIJ:-}" ] && command -v zellij >/dev/null 2>&1; then
  tab="$(SQUAD_SETTINGS="$settings" bash -c \
    '. "$1/lib/settings.sh"; squad_load_settings; printf "%s\n" "$SQUAD_CONDUCTOR_TAB"' \
    _ "$SCRIPTS" 2>/dev/null || true)"
  if [ -n "$tab" ]; then
    zellij action rename-tab "$tab" >/dev/null 2>&1 || true
    printf 'tab: %s\n\n' "$tab"
  fi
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
