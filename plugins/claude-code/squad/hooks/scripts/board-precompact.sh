#!/usr/bin/env bash
# PreCompact: steer the compaction summary of a Project Manager session that
# runs with board chat on (docs/board-chat.md).
#
# The summary must keep what was said to the person; routine activity may go,
# because the work log holds it and board-session.sh reads it back after the
# compaction. It runs beside pre-compact.sh, prints nothing for any other
# session or when the mode is off, and never blocks a compaction.
set -uo pipefail

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
input=""
[ -t 0 ] || input="$(timeout 5 cat 2>/dev/null)" || true

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
# shellcheck source=../../scripts/lib/board.sh
. "$PLUGIN_ROOT/scripts/lib/board.sh" 2>/dev/null || exit 0
state="$(board_session_state "$input")" || exit 0
# The launch set the state because board chat was on; only an explicit off stops it.
[ "$(head -1 "$state/mode" 2>/dev/null)" != off ] || exit 0

printf '%s\n' "Board chat is on. In the summary keep:
- every labelled message (DECISION, WARNING, DONE, STATUS, ANSWER) sent today, with its label and date;
- every open DECISION with its default and its deadline;
- every date promised to the Decider.
Routine activity may be dropped: the work log in $state/log holds it and is read back after compaction."
exit 0
