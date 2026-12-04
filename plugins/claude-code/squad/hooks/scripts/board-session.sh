#!/usr/bin/env bash
# SessionStart (startup, resume, clear, compact): hand the work log back to a
# Project Manager session that runs with board chat on (docs/board-chat.md).
#
# Which sessions it acts for:
#   - a session squad start launched with board chat on: SQUAD_BOARD_STATE
#     names its board state;
#   - an interactive session started any other way (claude typed in a shell,
#     claude --resume) when board chat is on in the project's settings and
#     the session runs in the conductor's own tab (conductor_session and
#     conductor_tab): that tab is where the Project Manager lives. It is
#     recorded by its session id (board_sessions_dir in lib/board.sh) so that
#     the other board hooks find its state and, because no system prompt
#     carries the rule for it, the rule is printed here in full, again after
#     every compaction.
# Every other session gets nothing: a headless run, a legacy meeting, a
# session in another tab or another zellij session. When such a session
# carries the id of one recorded earlier in the PM's tab (claude --resume in
# another tab, outside zellij, or headless), that record is removed, so its
# text shows and its turns are not blocked. Only a definite answer removes
# it: a tab that could not be read (zellij failed or timed out) keeps it, so
# a compaction in the real PM stays in board chat.
#
# For a board chat session it writes the mode, the resolved settings the
# other board hooks read and the session's registration (which squad
# board-chat status reads), then prints, for Claude to read: one line on the
# mode, the labelled messages shown in the last seven days in full, newest
# first, and then the newest hidden entries, cut short, until the output
# reaches its cap. On any failure it prints nothing and the session starts
# without its log.
#
# Shell and jq only: no Python start-up on a hook.
set -uo pipefail

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
input=""
[ -t 0 ] || input="$(timeout 5 cat 2>/dev/null)" || true

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
SCRIPTS="$PLUGIN_ROOT/scripts"

# forget: this session is definitely not the PM started by hand. Remove the
# record an earlier start in the PM's tab may have left for its id: the
# pointer and the registration it names. Then exit, with nothing printed.
forget() {
  local id file line=""
  # shellcheck source=../../scripts/lib/board.sh
  . "$SCRIPTS/lib/board.sh" 2>/dev/null || exit 0
  id="$(board_input_sid "$input")" && [ -n "$id" ] || exit 0
  file="$(board_sessions_dir)/$id"
  [ -f "$file" ] || exit 0
  { IFS= read -r line; } 2>/dev/null <"$file"
  if [[ "$line" == /* ]] && grep -qx 'how=adopted' "$line/sessions/$id" 2>/dev/null; then
    rm -f "$line/sessions/$id" 2>/dev/null
  fi
  rm -f "$file" 2>/dev/null
  exit 0
}

state="${SQUAD_BOARD_STATE:-}"
how=launched
# Only an interactive main session can be the PM started by hand: not a
# legacy meeting, not a headless run (the harness sets the entry point to
# cli for an interactive session), not a session outside zellij.
if [ -z "$state" ]; then
  [ -z "${SQUAD_MEETING_ID:-}" ] || exit 0
  [ "${CLAUDE_CODE_ENTRYPOINT:-}" = cli ] && [ -n "${ZELLIJ_SESSION_NAME:-}" ] \
    && [ -n "${ZELLIJ_PANE_ID:-}" ] || forget
  how=adopted
fi

RULE="$PLUGIN_ROOT/docs/board-chat.md"
CAP=9000          # the harness reads up to 10,000 characters of a hook's output
SHOWN_DAYS=7
HIDDEN_LINES=400  # newest hidden records considered; the cap cuts them further
NOTE_CHARS=300

# --- the settings -----------------------------------------------------------

resolved="$(bash -c '. "$1/lib/settings.sh"; squad_load_settings
  printf "%s\n%s\n%s\n%s\n%s\n%s\n%s\n" "$SQUAD_BOARD_CHAT" "$SQUAD_BOARD_STATUS_TIME" \
    "$SQUAD_BOARD_QUIET_DAYS" "$SQUAD_BOARD_LOG_DAYS" "$SQUAD_SCRATCH_ROOT" \
    "$SQUAD_CONDUCTOR_SESSION" "$SQUAD_CONDUCTOR_TAB"' _ "$SCRIPTS" 2>/dev/null)" || exit 0
{ IFS= read -r chat; IFS= read -r status_time; IFS= read -r quiet_days; IFS= read -r log_days
  IFS= read -r scratch_root; IFS= read -r conductor_session; IFS= read -r conductor_tab; } <<EOF
$resolved
EOF
case "$(printf '%s' "$chat" | tr '[:upper:]' '[:lower:]')" in
  on|true|yes|1) mode=on ;;
  *) mode=off ;;
esac

# shellcheck source=../../scripts/lib/board.sh
. "$SCRIPTS/lib/board.sh" 2>/dev/null || exit 0
command -v jq >/dev/null 2>&1 || [ "$how" = launched ] || exit 0
sid="$(printf '%s' "$input" | jq -r '.session_id? // "" | strings' 2>/dev/null)"
board_safe_id "$sid" || sid=""

# The tab of this pane, read from zellij (SQUAD_ZELLIJ names the command, for
# the tests), into tab. Fails when zellij gave no list of panes (it failed or
# timed out); a list without this pane leaves tab empty and succeeds.
pane_tab() {
  local zellij panes
  read -r -a zellij <<<"${SQUAD_ZELLIJ:-zellij}"
  panes="$(timeout 5 "${zellij[@]}" --session "$ZELLIJ_SESSION_NAME" action list-panes --json --all 2>/dev/null)" \
    || return 1
  printf '%s' "$panes" | jq -e 'type == "array"' >/dev/null 2>&1 || return 1
  tab="$(printf '%s' "$panes" | jq -r --arg pane "$ZELLIJ_PANE_ID" \
        'first(.[]? | select((.is_plugin // false) == false and ((.id // "") | tostring) == $pane)
               | .tab_name // empty | strings) // empty' 2>/dev/null)"
}

tab=""
if [ "$how" = adopted ]; then
  # Board chat on, the session id known, and the pane in the conductor's tab
  # of the conductor's zellij session.
  [ "$mode" = on ] && [ -n "$sid" ] && [ -n "$scratch_root" ] || exit 0
  [ "$ZELLIJ_SESSION_NAME" = "$conductor_session" ] || forget
  # A tab that could not be read is no answer: the record stays.
  pane_tab || exit 0
  [ -n "$tab" ] && [ "$tab" = "$conductor_tab" ] || forget
  state="$scratch_root/board-chat"
fi

# The harness process this hook runs under: the nearest ancestor called
# claude (SQUAD_HARNESS_COMM for the tests), with its start time, so that a
# registration is tied to one process and a reused process id is told apart.
harness_pid="" harness_started=""
p="$PPID"
for _ in 1 2 3 4 5 6 7 8; do
  [ "$p" -gt 1 ] 2>/dev/null || break
  stat="$(cat "/proc/$p/stat" 2>/dev/null)" || break
  comm="$(cat "/proc/$p/comm" 2>/dev/null)"
  read -r -a f <<<"${stat##*) }"
  if [ "$comm" = "${SQUAD_HARNESS_COMM:-claude}" ]; then
    harness_pid="$p" harness_started="${f[19]:-}"
    break
  fi
  p="${f[1]:-0}"
done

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

# The registration, for squad board-chat status and, for a session started by
# hand, for the other board hooks: KEY=VALUE lines under sessions/<id>, and
# the pointer from the id to the state. Old ones go after a fortnight.
if [ -n "$sid" ]; then
  board_now
  mkdir -p "$state/sessions" 2>/dev/null \
    && printf 'how=%s\npid=%s\nstarted=%s\nzellij=%s\npane=%s\ntab=%s\nat=%s\n' "$how" "$harness_pid" \
         "$harness_started" "${ZELLIJ_SESSION_NAME:-}" "${ZELLIJ_PANE_ID:-}" "$tab" "$BOARD_EPOCH" \
         >"$state/sessions/$sid.tmp" 2>/dev/null \
    && mv "$state/sessions/$sid.tmp" "$state/sessions/$sid" 2>/dev/null
  timeout 5 find "$state/sessions" -maxdepth 1 -type f -mtime +14 -delete 2>/dev/null
  if [ "$how" = adopted ]; then
    pointers="$(board_sessions_dir)"
    { mkdir -p "$pointers" && chmod 700 "$pointers" \
        && printf '%s\n' "$state" >"$pointers/$sid.tmp" && mv "$pointers/$sid.tmp" "$pointers/$sid"; } 2>/dev/null \
      || exit 0
    timeout 5 find "$pointers" -maxdepth 1 -type f -mtime +14 -delete 2>/dev/null
  fi
fi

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
if [ "$how" = adopted ]; then
  # Started by hand: no system prompt carries the rule, so it is given here,
  # and again after every compaction.
  rule_text="$(cat "$RULE" 2>/dev/null)" || rule_text=""
  # Without its rule the session would have every message hidden: undo.
  [ -n "$rule_text" ] || { rm -f "$(board_sessions_dir)/$sid" "$state/sessions/$sid"; exit 0; }
  header="Board chat is on. This session runs in the Project Manager's tab, so the board rule below applies to everything you write here. Unlabelled text is hidden and logged in $log. Last STATUS: ${last_status:-none in the work log}.

$rule_text"
fi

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
