#!/usr/bin/env bash
# MessageDisplay: in a Project Manager session that runs with board chat on
# (docs/board-chat.md), hide every assistant message that does not open with
# a label, and every labelled one whose opening fails a mechanical check (an
# internal reference or a work verb straight after the label). Log every
# message, shown or hidden, in the work log.
#
# The first batch of a message decides; later batches follow its verdict, so
# a message is never cut in half. A missing verdict means the first call
# failed and the harness showed it, so the rest shows too.
#
# Fail open: on any error or timeout the harness shows the original text, and
# so does this script whenever it cannot record its verdict. Display only: the
# transcript and what Claude sees keep the original. Shell and jq only; this
# runs for every streamed batch.
set -uo pipefail

input=""
[ -t 0 ] || input="$(cat)"

LIB="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}/scripts/lib/board.sh"
# shellcheck source=../../scripts/lib/board.sh
. "$LIB" 2>/dev/null || exit 0
board_init || exit 0
command -v jq >/dev/null 2>&1 || exit 0

# One jq call: the fields, the first batch's label and gate, then the delta.
# The trailing dot keeps the delta's own final newlines through $(...).
parsed="$(printf '%s' "$input" | jq -j "$BOARD_JQ"'
  (.delta // "" | tostring) as $d
  | (.index // 0) as $i
  | (if $i == 0 then ($d | board_label) else "" end) as $l
  | [(.message_id // "" | tostring), ($i | tostring), (.final == true | tostring),
     (.prompt_id // "" | tostring), (.session_id // "" | tostring),
     $l, (if $l != "" then ($d | board_gate($l)) else "" end)]
  | map(gsub("[\u001f\n]"; " ")) | join("\u001f"), "\n", $d, "."' 2>/dev/null)" || exit 0
header="${parsed%%$'\n'*}"
delta="${parsed#*$'\n'}"
delta="${delta%.}"
IFS=$'\x1f' read -r mid index final pid sid label gate <<<"$header"
board_safe_id "${mid:-}" || exit 0

umask 077
[ -d "$BOARD_MSG_DIR" ] || mkdir -p "$BOARD_MSG_DIR" 2>/dev/null || exit 0
verdict_file="$BOARD_MSG_DIR/$mid.v"
text_file="$BOARD_MSG_DIR/$mid.txt"

if [ "$index" = 0 ]; then
  verdict=hide
  [ -n "$label" ] && [ -z "$gate" ] && verdict=show
  printf '%s\x1f%s\x1f%s\n' "$verdict" "$label" "$gate" >"$verdict_file" 2>/dev/null || exit 0
  if [ -n "$label" ] && [ -n "$gate" ]; then
    board_turn_add "$pid" demoted "$label:$gate" 2>/dev/null
  fi
else
  IFS=$'\x1f' read -r verdict label gate <"$verdict_file" 2>/dev/null || verdict=show
  [ "$verdict" = hide ] || verdict=show
fi

printf '%s' "$delta" >>"$text_file" 2>/dev/null

if [ "$final" = true ] && [ -f "$text_file" ]; then
  board_now
  visible=false
  [ "$verdict" = show ] && visible=true
  origin="$(board_turn_origin "$pid")"
  turn=()
  if board_log message "$origin" "$visible" "$label" "$gate" "$sid" "$pid" <"$text_file" 2>/dev/null; then
    text=""
    IFS= read -r -d '' text <"$text_file"
    turn+=(logged "$(board_text_sha <<<"$text")")
  fi
  if [ "$visible" = true ]; then
    turn+=(visible "$label")
    { [ -d "$BOARD_STATUS_DIR" ] || mkdir -p "$BOARD_STATUS_DIR"; } 2>/dev/null \
      && printf '%s\n' "$BOARD_EPOCH" >"$BOARD_STATUS_DIR/last-visible" 2>/dev/null
  else
    [ -n "${text+set}" ] || IFS= read -r -d '' text <"$text_file"
    turn+=(hidden_final "${text:0:2000}")
  fi
  board_turn_add "$pid" "${turn[@]}" 2>/dev/null
  rm -f "$verdict_file" "$text_file"
fi

[ "$verdict" = hide ] && printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"MessageDisplay","displayContent":""}}'
exit 0
