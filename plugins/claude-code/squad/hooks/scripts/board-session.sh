#!/usr/bin/env bash
# SessionStart (startup, resume, clear, compact): hand the work log back to a
# Project Manager session that runs with board chat on (docs/board-chat.md).
#
# It acts only when SQUAD_BOARD_STATE names the session's board state, which
# squad start sets for the main PM alone; every other session gets nothing.
# It writes the mode and the resolved settings the other board hooks read,
# then prints, for Claude to read: one line on the mode, the labelled messages
# shown in the last seven days in full, newest first, and then the newest
# hidden entries, cut short, until the output reaches its cap. On any failure
# it prints nothing and the session starts without its log.
#
# Shell and jq only: no Python start-up on a hook.
set -uo pipefail

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
input=""
[ -t 0 ] || input="$(timeout 5 cat 2>/dev/null)" || true

state="${SQUAD_BOARD_STATE:-}"
[ -n "$state" ] || exit 0

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
SCRIPTS="$PLUGIN_ROOT/scripts"
RULE="$PLUGIN_ROOT/docs/board-chat.md"
CAP=9000          # the harness reads up to 10,000 characters of a hook's output
SHOWN_DAYS=7
HIDDEN_LINES=400  # newest hidden records considered; the cap cuts them further
NOTE_CHARS=300

# --- the settings -----------------------------------------------------------

resolved="$(bash -c '. "$1/lib/settings.sh"; squad_load_settings
  printf "%s\n%s\n%s\n%s\n" "$SQUAD_BOARD_CHAT" "$SQUAD_BOARD_STATUS_TIME" \
    "$SQUAD_BOARD_QUIET_DAYS" "$SQUAD_BOARD_LOG_DAYS"' _ "$SCRIPTS" 2>/dev/null)" || exit 0
{ IFS= read -r chat; IFS= read -r status_time; IFS= read -r quiet_days; IFS= read -r log_days; } <<EOF
$resolved
EOF
case "$(printf '%s' "$chat" | tr '[:upper:]' '[:lower:]')" in
  on|true|yes|1) mode=on ;;
  *) mode=off ;;
esac
# Every conductor wake starts with this sentence; wake.py is its one source.
wake_marker="$(sed -n "s/^MARKER = '\(.*\)'$/\1/p" "$SCRIPTS/wake.py" 2>/dev/null | head -1)"

umask 077
mkdir -p "$state" 2>/dev/null && chmod 700 "$state" 2>/dev/null || exit 0
write() { printf '%s\n' "$2" >"$state/$1.tmp" && mv "$state/$1.tmp" "$state/$1"; }
previous="$(head -1 "$state/mode" 2>/dev/null)"
write mode "$mode" || exit 0
# A changed mode is a record in the work log; `squad board-chat` writes its own.
if [ "$previous" != "$mode" ]; then
  # shellcheck source=../../scripts/lib/board.sh
  ( . "$SCRIPTS/lib/board.sh" && BOARD_STATE="$state" \
      && printf '%s' "$mode" | board_log mode auto false "" "" "" "" ) 2>/dev/null
fi
# Housekeeping, here because a session start is rare and cheap to extend: the
# day logs past board_log_days and what interrupted turns and messages left.
# A compaction can fall inside a long turn, so it keeps the turn and message
# files (and the once-per-turn mark); startup, resume and clear prune them.
start_source="$(printf '%s' "$input" | jq -r '.source? // "" | strings' 2>/dev/null)"
leftovers=prune
[ "$start_source" = compact ] && leftovers=keep
( . "$SCRIPTS/lib/board.sh" && BOARD_STATE="$state" && board_prune "$log_days" "" "$leftovers" ) 2>/dev/null
write config "$(printf 'status_time=%s\nquiet_days=%s\nlog_days=%s\nwake_marker=%s' \
  "$status_time" "$quiet_days" "$log_days" "$wake_marker")" || exit 0

if [ "$mode" = off ]; then
  printf 'Board chat is off in this project: write as usual. The board rule in your system prompt does not apply until it is switched on again.\n'
  exit 0
fi

# Without these the board hooks fail open: say so plainly rather than hide nothing silently.
missing="" verb=is
for tool in jq flock; do
  command -v "$tool" >/dev/null 2>&1 && continue
  [ -n "$missing" ] && verb=are
  missing="${missing:+$missing and }$tool"
done
if [ -n "$missing" ]; then
  printf 'Board chat is on, but %s %s missing on this machine, so every message shows and the work log is not kept. Write as usual until it is installed and the session is started again.\n' "$missing" "$verb"
  exit 0
fi

# --- the log ----------------------------------------------------------------

log="$state/log"
all=()
recent=()
if [ -d "$log" ]; then
  cutoff="$(date -d "$((SHOWN_DAYS - 1)) days ago" +%Y-%m-%d)"
  while IFS= read -r file; do
    [ -n "$file" ] || continue
    all+=("$log/$file")
    [[ "${file%.jsonl}" < "$cutoff" ]] || recent+=("$log/$file")
  done < <(find "$log" -maxdepth 1 -type f -name '????-??-??.jsonl' -printf '%f\n' 2>/dev/null | sort -r)
fi

# Newest first: the files are in reverse date order and tac reverses each.
newest_first() { [ "$#" -gt 0 ] && tac "$@" 2>/dev/null; }
visible='"visible": ?true'

last_status="$(newest_first "${all[@]}" | grep -E '"label": ?"STATUS"' | grep -E "$visible" \
  | jq -R -r 'fromjson? | select(.visible == true and .label == "STATUS")
              | (.ts | fromdateiso8601? | strflocaltime("%Y-%m-%d")) // empty' 2>/dev/null | head -1)"

header="Board chat is on. Unlabelled text is hidden and logged in $log. Last STATUS: ${last_status:-none in the work log}.
The rule is $RULE; if your system prompt does not carry it, read that file now."

jq -n -r --arg header "$header" --argjson cap "$CAP" --argjson note "$NOTE_CHARS" \
  --slurpfile shown <(newest_first "${recent[@]}" | grep -E "$visible" \
    | jq -R -c 'fromjson? | select(.kind == "message" and .visible == true)' 2>/dev/null) \
  --slurpfile hidden <(newest_first "${recent[@]}" | grep -vE "$visible" | head -n "$HIDDEN_LINES" \
    | jq -R -c 'fromjson? | select(type == "object" and (.kind != "turn" or (.text // "") != ""))' 2>/dev/null) '
  def when: (.ts | fromdateiso8601? | strflocaltime("%Y-%m-%d %H:%M")) // (.ts // "?" | tostring);
  def text: (.text // "") | tostring;
  # A prompt is cut to its first line; an agent notification to its summary.
  def first: (capture("<summary>(?<s>[^<]*)</summary>").s // (sub("^\\s+"; "") | split("\n")[0]));
  def short: if .kind == "prompt" then (text | first) else (text | gsub("\\s+"; " ")) end
             | if length > $note then .[0:$note] + "..." else . end;
  def entry($t):
    if .kind == "failure" then "\(when) failure \(.origin // "unknown") turn failed (\(.gate // "unknown")): \($t)"
    else "\(when) \(.kind // "entry") \(.origin // "unknown"): \($t)" end;
  # Lines go in while they fit; the line that does not is cut, and the rest is left out.
  def fill($lines; $limit):
    reduce $lines[] as $line (.;
      if .full then .
      elif (.out | length) + 1 + ($line | length) <= $limit then .out += "\n" + $line
      else (($limit - (.out | length) - 5) as $room
            | if $room > 80 then .out += "\n" + $line[0:$room] + "..." else . end
            | .full = true)
      end);
  "Hidden entries were left out: the shown messages filled this read-back. squad log prints them." as $left
  | {out: $header, full: false}
  | fill([ "", "Shown messages, last seven days, newest first:" ]
         + (if ($shown | length) == 0 then ["None."] else [ $shown[] | entry(text) ] end);
         $cap - ($left | length) - 2)
  | if .full then .out += "\n" + $left
    else fill([ "", "Hidden entries, newest first:" ]
           + (if ($hidden | length) == 0 then ["None."] else [ $hidden[] | entry(short) ] end); $cap)
    end
  | .out' 2>/dev/null || printf '%s\n' "$header"
exit 0
