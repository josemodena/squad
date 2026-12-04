#!/usr/bin/env bash
# UserPromptSubmit: in a Project Manager session that runs with board chat on
# (docs/board-chat.md), record each prompt and where it came from.
#
# A prompt is "auto" when it is a background task's notification, a wake-up
# the PM scheduled ([wake]) or the conductor's wake; anything else is
# "typed". The origin is added to the turn record, which accumulates: a
# notification can arrive mid-turn with the same prompt_id. The prompt itself
# goes into the work log, cut to 4,000 characters.
#
# It hands Claude, once, the notes the Stop hook left for this turn, and a
# line when board chat was switched on after the session started. It never
# blocks; on any failure the prompt reaches Claude unchanged.
set -uo pipefail

input=""
[ -t 0 ] || input="$(timeout 5 cat)"

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
# shellcheck source=../../scripts/lib/board.sh
. "$PLUGIN_ROOT/scripts/lib/board.sh" 2>/dev/null || exit 0
board_init "$input" || exit 0
command -v jq >/dev/null 2>&1 || exit 0

parsed="$(printf '%s' "$input" | jq -j '
  ([(.prompt_id // "" | tostring), (.session_id // "" | tostring)]
   | map(gsub("[\u001f\n]"; " ")) | join("\u001f")), "\n", (.prompt // "" | tostring), "."' 2>/dev/null)" || exit 0
header="${parsed%%$'\n'*}"
prompt="${parsed#*$'\n'}"
prompt="${prompt%.}"
IFS=$'\x1f' read -r pid sid <<<"$header"

# The registration's time is when the board hooks last acted for the session
# (squad board-chat status reads it).
board_safe_id "$sid" && [ -f "$BOARD_STATE/sessions/$sid" ] && touch "$BOARD_STATE/sessions/$sid" 2>/dev/null

origin="$(board_origin "$prompt")"
# A new prompt for this id: the Stop hook may block once more.
board_safe_id "$pid" && rm -f "$BOARD_TURN_DIR/$pid.blocked" 2>/dev/null
board_turn_add "$pid" origin "$origin" 2>/dev/null
printf '%s' "$prompt" | board_log prompt "$origin" false "" "" "$sid" "$pid" "$BOARD_PROMPT_CAP" 2>/dev/null

context=""
# Take the notes away first, so a note is given once even if two prompts race.
taken="$BOARD_FEEDBACK.$$"
if [ -s "$BOARD_FEEDBACK" ] && mv "$BOARD_FEEDBACK" "$taken" 2>/dev/null; then
  # A Stop hook that opened the notes before the move finishes its write first.
  context="$(flock -w 2 "$taken" cat "$taken" 2>/dev/null)"
  rm -f "$taken"
fi

# board-session.sh writes the mode and then the config at every start, so a
# mode file newer than the config was switched since; tell that once.
told="$BOARD_STATUS_DIR/mode-told"
if [ "$BOARD_MODE_FILE" -nt "$BOARD_CONFIG" ] && { [ ! -e "$told" ] || [ "$BOARD_MODE_FILE" -nt "$told" ]; }; then
  context="Board chat is on: only messages that open with a label (DECISION, WARNING, DONE, STATUS or ANSWER) are shown; other text is hidden and kept in the work log. The rule is $PLUGIN_ROOT/docs/board-chat.md.${context:+

$context}"
  ( umask 077; mkdir -p "$BOARD_STATUS_DIR" && : >"$told" && touch -r "$BOARD_MODE_FILE" "$told" ) 2>/dev/null
fi

if [ -n "$context" ]; then
  jq -nc --arg c "$context" '{hookSpecificOutput: {hookEventName: "UserPromptSubmit", additionalContext: $c}}'
fi
exit 0
