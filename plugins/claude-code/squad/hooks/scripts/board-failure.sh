#!/usr/bin/env bash
# StopFailure: in a Project Manager session that runs with board chat on
# (docs/board-chat.md), record that the turn ended on an API error.
#
# The harness runs this instead of Stop when a turn fails (not signed in, a
# usage or rate limit, a server error, a prompt that is too long, low credit).
# It appends one "failure" record to the work log: the error kind in the gate
# field, the harness's error text (and its details, when given) as the text,
# so `squad log` and the session-start read-back say the turn failed. It then
# removes the turn file, which no Stop hook will close. No corrective reply
# follows: the harness ignores this hook's output and exit code.
#
# A headless run (claude -p) exits as soon as the failed turn ends, and the
# harness then stops its hooks, often before the record is written. So once
# the input is read, the rest runs in its own session (setsid), which outlives
# the harness; without setsid, or when the input is too large to hand over,
# it runs here. SQUAD_BOARD_FAILURE_INLINE=1 keeps it here (the tests).
#
# Shell and jq only. On any failure it writes nothing.
set -uo pipefail

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
# shellcheck source=../../scripts/lib/board.sh
. "$PLUGIN_ROOT/scripts/lib/board.sh" 2>/dev/null || { [ -t 0 ] || timeout 5 cat >/dev/null 2>&1; exit 0; }

# Read the hook's input first, on every path.
input=""
if [ -n "${SQUAD_BOARD_FAILURE_INPUT+set}" ]; then
  input="$SQUAD_BOARD_FAILURE_INPUT"
  unset SQUAD_BOARD_FAILURE_INPUT
else
  # A built-in read: no process to start before the hand-over.
  [ -t 0 ] || IFS= read -r -d '' -t 5 input || true
  if [ -n "$input" ] && board_session_state "$input" >/dev/null && [ "${SQUAD_BOARD_FAILURE_INLINE:-}" != 1 ] \
     && command -v setsid >/dev/null 2>&1 \
     && SQUAD_BOARD_FAILURE_INPUT="$input" setsid -f bash "${BASH_SOURCE[0]}" </dev/null >/dev/null 2>&1; then
    exit 0
  fi
fi

board_init "$input" || exit 0
command -v jq >/dev/null 2>&1 || exit 0

# The kind is one of the documented error types; anything else is "unknown".
parsed="$(printf '%s' "$input" | jq -j 'if type != "object" then error("not an object") else . end
  | ((.error // "") | tostring | if test("^[a-z][a-z_]{0,39}$") then . else "unknown" end) as $kind
  | ([(.prompt_id // "" | tostring), (.session_id // "" | tostring), $kind]
     | map(gsub("[\u001f\n]"; " ")) | join("\u001f")), "\n",
    ([(.last_assistant_message // "" | tostring), (.error_details // "" | tostring)]
     | map(select(. != "")) | join("\n")), "."' 2>/dev/null)" || exit 0
[ -n "$parsed" ] || exit 0
header="${parsed%%$'\n'*}"
text="${parsed#*$'\n'}"
text="${text%.}"
IFS=$'\x1f' read -r pid sid kind <<<"$header"
board_safe_id "$pid" || pid=""

origin=typed
[ -n "$pid" ] && origin="$(board_turn_origin "$pid")"
printf '%s' "$text" | board_log failure "$origin" false "" "${kind:-unknown}" "$sid" "$pid" 2>/dev/null
[ -n "$pid" ] && board_turn_clear "$pid" 2>/dev/null
exit 0
