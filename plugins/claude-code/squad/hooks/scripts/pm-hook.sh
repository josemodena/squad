#!/usr/bin/env bash
# UserPromptSubmit (prompt) and Stop (stop) for a Project Manager role that
# squad start launched (pm_sessions.py): the management session is shown what
# waits for it in the relay; the work session's turn end runs the clocks
# (resend, unanswered question, daily STATUS, quiet days, stale briefing).
#
# Only the exact launch and session pm_sessions.py recorded is acted for; any
# other session, including one that inherited the role variables, gets
# nothing. It never fails a session: on any error the prompt goes through and
# the turn ends.
set -uo pipefail

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
input=""
[ -t 0 ] || input="$(timeout 5 cat 2>/dev/null)" || true

case "${1:-}" in prompt|stop) ;; *) exit 0 ;; esac
[ -n "${SQUAD_PM_ROLE:-}" ] && [ -n "${SQUAD_PM_LAUNCH:-}" ] || exit 0
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
printf '%s' "$input" | timeout 8 python3 "$PLUGIN_ROOT/scripts/pm_sessions.py" "_$1" 2>/dev/null || true
exit 0
