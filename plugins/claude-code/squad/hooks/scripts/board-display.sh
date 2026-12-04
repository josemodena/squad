#!/usr/bin/env bash
# MessageDisplay: in a Project Manager session that runs with board chat on
# (docs/board-chat.md), hide every assistant message that does not open with
# a label, and every labelled one whose opening fails a mechanical check (an
# internal reference or a work verb straight after the label). Log every
# message, shown or hidden, in the work log.
#
# The first batch of a message decides; later batches follow its verdict, so
# a message is never cut in half. A blank batch, or one that is only the start
# of a label ("DEC") or of a harness message ("API Err"), holds the decision
# to the next batch, which decides on the text so far and, when it shows,
# shows the held text with it.
#
# The harness writes its own errors (sign-in, API, usage and credit) as
# assistant text. A message that starts with one of their prefixes
# (BOARD_HARNESS in lib/board.sh) always shows and is logged with the gate
# "harness", whatever its label: a model that imitates one only shows more. A missing
# verdict means the first call failed and the harness showed it, so the rest
# shows too.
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
board_init "$input" || exit 0
command -v jq >/dev/null 2>&1 || exit 0

# board_partial: the text could still become a label once more arrives: it
# is, after leading space, a proper start of a label or its opening, with
# nothing after it.
PARTIAL_JQ='
def board_partial:
  sub("^\\s+"; "") as $s
  | ("'"$BOARD_LABELS"'" | split("|")) as $labels
  | ($s | test("^(\\*\\*?|#+ ?)$"))
    or ((($s | capture("^(\\*\\*|#+ )?(?<r>[A-Z]+)$")?.r) // "") as $r
        | $r != "" and any($labels[]; startswith($r) and . != $r));'

# One jq call: the fields, whether the batch is blank or a held label start,
# its label and gate, then the delta. A malformed index or delta fails jq, so
# the text shows. The trailing dot keeps the delta's own final newlines
# through $(...).
parsed="$(printf '%s' "$input" | jq -j "$BOARD_JQ$PARTIAL_JQ"'
  (.delta // "") as $d
  | (.index // 0) as $i
  | if ($d | type) != "string" or ($i | type) != "number" or $i < 0 or ($i | floor) != $i
    then error("malformed") else . end
  | (($d | test("\\S") | not) or ($d | board_partial) or ($d | board_harness_partial)) as $blank
  | ($blank | not and ($d | board_harness)) as $h
  | (if $blank or $h then "" else ($d | board_label) end) as $l
  | [(.message_id // "" | tostring), ($i | tostring), (.final == true | tostring),
     (.prompt_id // "" | tostring), (.session_id // "" | tostring), ($blank | tostring),
     $l, (if $h then "harness" elif $l != "" then ($d | board_gate($l)) else "" end)]
  | map(gsub("[\u001f\n]"; " ")) | join("\u001f"), "\n", $d, "."' 2>/dev/null)" || exit 0
header="${parsed%%$'\n'*}"
delta="${parsed#*$'\n'}"
delta="${delta%.}"
IFS=$'\x1f' read -r mid index final pid sid blank label gate <<<"$header"
board_safe_id "${mid:-}" || exit 0

umask 077
[ -d "$BOARD_MSG_DIR" ] || mkdir -p "$BOARD_MSG_DIR" 2>/dev/null || exit 0
verdict_file="$BOARD_MSG_DIR/$mid.v"
text_file="$BOARD_MSG_DIR/$mid.txt"

# Decide on this batch when it is the first, or every batch before it was
# blank or held. Such a batch only defers the decision.
verdict="" held=""
if [ "$index" != 0 ]; then
  IFS=$'\x1f' read -r verdict saved_label saved_gate <"$verdict_file" 2>/dev/null || verdict=show
fi
if [ "$verdict" = pending ] && [ -s "$text_file" ]; then
  # Decide on the text so far, not on this batch alone. Fail open: show.
  IFS= read -r -d '' held <"$text_file"
  if decided="$(jq -n -j "$BOARD_JQ$PARTIAL_JQ"'
      (($t | test("\\S") | not) or ($t | board_partial) or ($t | board_harness_partial)) as $p
      | ($p | not and ($t | board_harness)) as $h
      | (if $p or $h then "" else ($t | board_label) end) as $l
      | [($p | tostring), $l, (if $h then "harness" elif $l != "" then ($t | board_gate($l)) else "" end)]
      | join("\u001f")' \
      --arg t "$held$delta" 2>/dev/null)"; then
    IFS=$'\x1f' read -r blank label gate <<<"$decided"
  else
    verdict=show label="" gate="" held=""
  fi
fi
if [ "$index" = 0 ] || [ "$verdict" = pending ]; then
  if [ "$blank" = true ]; then
    verdict=pending label="" gate=""
  elif [ "$gate" = harness ]; then
    verdict=show
  else
    verdict=hide
    [ -n "$label" ] && { [ -z "$gate" ] || [ "$label" = WARNING ]; } && verdict=show
  fi
  printf '%s\x1f%s\x1f%s\n' "$verdict" "$label" "$gate" >"$verdict_file" 2>/dev/null || exit 0
  if [ -n "$label" ] && [ -n "$gate" ]; then
    if [ "$verdict" = show ]; then
      board_turn_add "$pid" flagged "$label:$gate" 2>/dev/null
    else
      board_turn_add "$pid" demoted "$label:$gate" 2>/dev/null
    fi
  fi
else
  label="${saved_label:-}" gate="${saved_gate:-}"
  [ "$verdict" = hide ] || verdict=show
fi

printf '%s' "$delta" >>"$text_file" 2>/dev/null

if [ "$final" = true ]; then
  # A message that cannot reach the log must reach the screen.
  [ -f "$text_file" ] || exit 0
  board_now
  visible=false
  [ "$verdict" = show ] && visible=true
  origin="$(board_turn_origin "$pid")"
  turn=()
  if board_log message "$origin" "$visible" "$label" "$gate" "$sid" "$pid" <"$text_file" 2>/dev/null; then
    text=""
    IFS= read -r -d '' text <"$text_file"
    turn+=(logged "$(board_text_sha <<<"$text")")
  else
    verdict=show
  fi
  if [ "$gate" = harness ]; then
    # Shown, but not the PM's reply: it counts for no check and no quiet limit.
    turn+=(harness 1)
  elif [ "$visible" = true ]; then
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

case "$verdict" in
  hide|pending) printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"MessageDisplay","displayContent":""}}' ;;
  # The held start of the label was hidden: show it with this batch.
  show) [[ "$held" =~ [^[:space:]] ]] && jq -n -c --arg c "$held$delta" \
          '{hookSpecificOutput: {hookEventName: "MessageDisplay", displayContent: $c}}' 2>/dev/null ;;
esac
exit 0
