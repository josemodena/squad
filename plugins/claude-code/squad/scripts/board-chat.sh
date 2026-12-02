#!/usr/bin/env bash
# squad board-chat on|off|status: switch board chat for this project.
# squad log [--since 2h] [--shown] [--day YYYY-MM-DD]: print the work log.
#
# "on" and "off" write board_chat in the project's settings file and the mode
# file the board hooks read, so a PM session started with board chat on
# follows the switch at once. The rule itself is part of the PM's system
# prompt, which only a launch by squad start sets. Each switch is a "mode"
# record in the work log. "status" and "log" change nothing.
# See docs/board-chat.md for the rule.
set -euo pipefail
SQUAD_TOOL="board-chat.sh"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/settings.sh
. "$SCRIPT_DIR/lib/settings.sh"
# shellcheck source=lib/board.sh
. "$SCRIPT_DIR/lib/board.sh"

usage() {
  printf 'usage: squad board-chat on|off|status\n       squad log [--since 2h] [--shown] [--day YYYY-MM-DD]\n' >&2
  exit 2
}
[ "$#" -ge 1 ] || usage
case "$1" in
  on|off|status) [ "$#" -eq 1 ] || usage; action="$1" ;;
  log) action=log; shift ;;
  *) usage ;;
esac

squad_load_settings
state="$SQUAD_SCRATCH_ROOT/board-chat"
BOARD_STATE="$state"

normalise() {
  case "$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" in
    on|true|yes|1) printf 'on' ;;
    *) printf 'off' ;;
  esac
}

# Replace the board_chat line in the front matter, or add one before the line
# that closes it. The body below the front matter is never touched.
write_setting() {
  local file tmp
  file="$(readlink -f "$SQUAD_SETTINGS_FILE")"
  tmp="$(mktemp "$file.XXXXXX")"
  if ! awk -v value="$1" '
      BEGIN { started = 0; finished = 0; done = 0 }
      !started { print; if ($0 ~ /^---[ \t\r]*$/) started = 1; next }
      finished { print; next }
      /^(---|\.\.\.)[ \t\r]*$/ {
        if (!done) print "board_chat: " value
        done = 1; finished = 1; print; next
      }
      /^board_chat[ \t]*:/ { if (!done) print "board_chat: " value; done = 1; next }
      { print }
      END { if (!done) exit 3 }
    ' "$file" >"$tmp"; then
    rm -f "$tmp"
    squad_die "cannot find the front matter of $file to write board_chat"
  fi
  chmod --reference="$file" "$tmp" 2>/dev/null || true
  mv "$tmp" "$file"
}

write_mode() {
  ( umask 077
    mkdir -p "$state"
    chmod 700 "$state"
    printf '%s\n' "$1" >"$state/mode.tmp"
    mv "$state/mode.tmp" "$state/mode" )
}

# The work log as plain text: one entry per record, oldest first, continuation
# lines indented. Today by default; --day picks a day, --since reaches back
# across days; --shown keeps the messages that reached the screen.
print_log() {
  local since="" shown=false day="" cutoff=0 seconds files=() file first
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --since) [[ "${2:-}" =~ ^([0-9]+)([mhd])$ ]] || usage
               case "${BASH_REMATCH[2]}" in m) seconds=60 ;; h) seconds=3600 ;; d) seconds=86400 ;; esac
               since=$((BASH_REMATCH[1] * seconds)); shift 2 ;;
      --shown) shown=true; shift ;;
      --day)   [[ "${2:-}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && date -d "$2" >/dev/null 2>&1 || usage
               day="$2"; shift 2 ;;
      *) usage ;;
    esac
  done
  board_now
  if [ -n "$since" ]; then
    cutoff=$((BOARD_EPOCH - since))
    printf -v first '%(%Y-%m-%d)T' "$cutoff"
    if [ -d "$state/log" ]; then
      while IFS= read -r file; do
        [[ "${file%.jsonl}" < "$first" ]] || files+=("$state/log/$file")
      done < <(find "$state/log" -maxdepth 1 -type f -name '????-??-??.jsonl' -printf '%f\n' | sort)
    fi
  else
    file="$state/log/${day:-$BOARD_DAY}.jsonl"
    [ -f "$file" ] && files+=("$file")
  fi
  local when='%H:%M'
  { [ -n "$since" ] || [ -n "$day" ]; } && when='%Y-%m-%d %H:%M'
  out=""
  if [ "${#files[@]}" -gt 0 ]; then
    out="$(cat "${files[@]}" | jq -R -r --argjson cutoff "$cutoff" --argjson shown "$shown" --arg when "$when" '
      fromjson? | select(type == "object")
      | ((.ts // "") | tostring | fromdateiso8601? // null) as $t
      | select($cutoff == 0 or ($t != null and $t >= $cutoff))
      | select($shown == false or (.kind == "message" and .visible == true))
      | (if $t == null then "?" else ($t | strflocaltime($when)) end) as $at
      | (if .kind == "message" then
           (if .gate == "harness" then " shown (harness)"
            elif .visible == true then " shown " + (.label // "")
            else " hidden" + (if (.label // "") != "" then " " + .label + " (" + (.gate // "") + ")" else "" end)
            end)
         elif .kind == "failure" then " turn failed (" + ((.gate // "unknown") | tostring) + ")"
         else "" end) as $seen
      | "\($at) \(.kind // "entry") \(.origin // "unknown")\($seen): \((.text // "") | tostring | sub("\\s+$"; "") | gsub("\n"; "\n  "))"')"
  fi
  if [ -n "$out" ]; then
    printf '%s\n' "$out"
  else
    printf 'No entries in the work log (%s) for that period.\n' "$state/log"
  fi
}

if [ "$action" = log ]; then
  print_log "$@"
  exit 0
fi

if [ "$action" = status ]; then
  printf 'Board chat: %s (board_chat in %s)\n' "$(normalise "$SQUAD_BOARD_CHAT")" "$SQUAD_SETTINGS_FILE"
  if [ -r "$state/mode" ]; then
    printf 'Mode file: %s, read by the board hooks of a PM session started with board chat on\n' \
      "$(head -1 "$state/mode")"
  else
    printf 'Mode file: none yet; it is written when a PM session starts with board chat on\n'
  fi
  days=0
  newest=""
  if [ -d "$state/log" ]; then
    days="$(find "$state/log" -maxdepth 1 -name '????-??-??.jsonl' | wc -l | tr -d ' ')"
    newest="$(find "$state/log" -maxdepth 1 -name '????-??-??.jsonl' -printf '%f\n' | sort | tail -1)"
  fi
  if [ "$days" -gt 0 ]; then
    printf 'Work log: %s (%s days, newest %s)\n' "$state/log" "$days" "${newest%.jsonl}"
  else
    printf 'Work log: %s (empty)\n' "$state/log"
  fi
  exit 0
fi

write_setting "$action"
write_mode "$action"
printf '%s' "$action" | board_log mode typed false "" "" "" "" \
  || printf 'squad: could not write the switch to the work log in %s\n' "$state/log" >&2
if [ "$action" = on ]; then
  printf 'Board chat is on for this project. The next PM session started by squad start gets the rule; a session already running keeps how it was started until it is started again.\n'
else
  printf 'Board chat is off for this project. The board hooks of a running PM session stop at once; its system prompt keeps the rule until the session is started again.\n'
fi
