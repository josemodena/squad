#!/usr/bin/env bash
# Every turn boundary: keep the session's activity record for the conductor.
#
# UserPromptSubmit, Stop, StopFailure, SubagentStop, PostToolBatch,
# PermissionRequest, AskUserQuestion, Notification, SessionStart and SessionEnd
# all come here. The record says when a turn started and ended, how it ended,
# whether a dialog waits and which zellij pane the harness runs in, so the
# conductor can tell an idle session from a busy one without asking a model.
# When a turn, or an agent it started, ends on a usage limit, the record also
# gets the reset time and one wake is scheduled for just after it.
#
# It prints nothing and never fails a session: a record that cannot be written
# makes the conductor skip, which is the cautious side.
set -uo pipefail

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
hook_input=""
[ -t 0 ] || hook_input="$(timeout 5 cat 2>/dev/null || true)"

# A meeting has its own identity and is never woken.
[ -z "${SQUAD_MEETING_ID:-}" ] || exit 0

printf '%s' "$hook_input" | timeout 15 python3 "$PLUGIN_ROOT/scripts/wake.py" hook >/dev/null 2>&1 || true
exit 0
