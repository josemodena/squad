#!/usr/bin/env bash
# squad board-chat on|off|status: switch board chat for this project.
# squad log [--since 2h] [--shown] [--day YYYY-MM-DD]: print the work log.
#
# "on" and "off" write board_chat in the project's settings file and the mode
# file the board hooks read, so a PM session started with board chat on
# follows the switch at once. The rule itself is part of the PM's system
# prompt when squad start launches it; a PM started by hand in the conductor's
# tab gets it from its session-start hook. Each switch is a "mode" record in
# the work log. "status" and "log" change nothing; "status" also says, for
# every session running in the project, whether its board hooks act.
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

# The harness sessions running in this project, and for each whether its board
# hooks act: the setting says what should happen, this says what does. A
# session counts as active when squad start launched it with the board state
# in its environment, or when its own session-start hook recorded it
# (sessions/<id> under the state, tied to its process id and start time).
# Anything else shows its text as written and writes no work log.
# SQUAD_HARNESS_COMM names the harness's process, for the tests.
proc_env() {  # PID NAME: a variable from a process's environment, or nothing
  { tr '\0' '\n' <"/proc/$1/environ" | sed -n "s/^$2=//p" | head -1; } 2>/dev/null || true
}
print_sessions() {
  local project comm pid stat fields started cwd file key value found how tab at seen line
  local reg_pid reg_started reg_how reg_tab reg_at count=0 this="${CLAUDE_PID:-}"
  project="$(cd "$(dirname "$(readlink -f "$SQUAD_SETTINGS_FILE")")/.." && pwd -P)"
  comm="${SQUAD_HARNESS_COMM:-claude}"
  printf 'Sessions in %s:\n' "$project"
  for stat in /proc/[0-9]*/stat; do
    pid="${stat#/proc/}"; pid="${pid%/stat}"
    [ "$(cat "/proc/$pid/comm" 2>/dev/null)" = "$comm" ] || continue
    cwd="$(readlink "/proc/$pid/cwd" 2>/dev/null)" || continue
    case "$cwd/" in "$project"/*) ;; *) continue ;; esac
    line="$(cat "$stat" 2>/dev/null)" || continue
    read -r -a fields <<<"${line##*) }"
    started="${fields[19]:-}"
    count=$((count + 1))
    found="" how="" tab="" at=""
    if [ -d "$state/sessions" ]; then
      for file in "$state/sessions"/*; do
        [ -f "$file" ] || continue
        reg_pid="" reg_started="" reg_how="" reg_tab="" reg_at=""
        while IFS='=' read -r key value; do
          case "$key" in
            pid) reg_pid="$value" ;; started) reg_started="$value" ;; how) reg_how="$value" ;;
            tab) reg_tab="$value" ;; at) reg_at="$value" ;;
          esac
        done <"$file"
        [ "$reg_pid" = "$pid" ] && [ "$reg_started" = "$started" ] || continue
        if [ -z "$found" ] || [ "${reg_at:-0}" -gt "${at:-0}" ]; then
          found="$file" how="$reg_how" tab="$reg_tab" at="$reg_at"
        fi
      done
    fi
    printf '  process %s, started %s%s: ' "$pid" \
      "$(ps -o lstart= -p "$pid" 2>/dev/null | sed 's/^ *//;s/ *$//')" \
      "$([ "$pid" = "$this" ] && printf ' (this session)')"
    if [ -n "$found" ]; then
      printf -v seen '%(%Y-%m-%d %H:%M)T' "$(stat -c %Y "$found")"
      if [ "$how" = adopted ]; then
        printf "board chat ACTIVE, recognised in the PM's tab '%s'; board hooks last acted %s\n" "$tab" "$seen"
      else
        printf 'board chat ACTIVE, launched by squad start; board hooks last acted %s\n' "$seen"
      fi
    elif [ -n "$(proc_env "$pid" SQUAD_BOARD_STATE)" ]; then
      printf 'board chat ACTIVE, launched by squad start (no registration: its hooks are older than this check)\n'
    else
      local zs zp
      zs="$(proc_env "$pid" ZELLIJ_SESSION_NAME)" zp="$(proc_env "$pid" ZELLIJ_PANE_ID)"
      printf 'board chat NOT ACTIVE: its text shows as written and nothing reaches the work log. '
      if [ -z "$zs" ]; then
        printf 'It runs outside zellij. '
      elif [ "$zs" != "$SQUAD_CONDUCTOR_SESSION" ]; then
        printf "It runs in zellij session '%s', not '%s'. " "$zs" "$SQUAD_CONDUCTOR_SESSION"
      else
        local zt zellij
        read -r -a zellij <<<"${SQUAD_ZELLIJ:-zellij}"
        zt="$({ timeout 5 "${zellij[@]}" --session "$zs" action list-panes --json --all \
                | jq -r --arg pane "$zp" 'first(.[]? | select((.is_plugin // false) == false
                    and ((.id // "") | tostring) == $pane) | .tab_name // empty | strings) // empty'; } 2>/dev/null || true)"
        if [ -n "$zt" ] && [ "$zt" != "$SQUAD_CONDUCTOR_TAB" ]; then
          printf "It runs in tab '%s', not in the PM's tab '%s'. " "$zt" "$SQUAD_CONDUCTOR_TAB"
        elif [ -n "$zt" ]; then
          printf "It runs in the PM's tab '%s' but its board hooks never recorded it: it was started before a version of the plugin that recognises a session started by hand, or its hooks failed. " "$zt"
        else
          printf "It runs in pane %s of zellij session '%s', whose tab could not be read. " "$zp" "$zs"
        fi
      fi
      printf "Start the PM again with squad start, or with claude in the tab '%s'.\n" "$SQUAD_CONDUCTOR_TAB"
    fi
  done
  [ "$count" -gt 0 ] || printf '  none running\n'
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
  print_sessions
  exit 0
fi

write_setting "$action"
write_mode "$action"
printf '%s' "$action" | board_log mode typed false "" "" "" "" \
  || printf 'squad: could not write the switch to the work log in %s\n' "$state/log" >&2
if [ "$action" = on ]; then
  printf 'Board chat is on for this project. The next PM session started by squad start, or by hand in the tab %s, gets the rule; a session already running keeps how it was started until it is started again.\n' "$SQUAD_CONDUCTOR_TAB"
else
  printf 'Board chat is off for this project. The board hooks of a running PM session stop at once; its system prompt keeps the rule until the session is started again.\n'
fi
