#!/usr/bin/env bash
# squad board-chat on|off|status: switch board chat for this project.
#
# "on" and "off" write board_chat in the project's settings file and the mode
# file the board hooks read, so a PM session started with board chat on
# follows the switch at once. The rule itself is part of the PM's system
# prompt, which only a launch by squad start sets. "status" changes nothing.
# See docs/board-chat.md for the rule.
set -euo pipefail
SQUAD_TOOL="board-chat.sh"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/settings.sh
. "$SCRIPT_DIR/lib/settings.sh"

usage() { printf 'usage: squad board-chat on|off|status\n' >&2; exit 2; }
[ "$#" -eq 1 ] || usage
case "$1" in on|off|status) action="$1" ;; *) usage ;; esac

squad_load_settings
state="$SQUAD_SCRATCH_ROOT/board-chat"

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
if [ "$action" = on ]; then
  printf 'Board chat is on for this project. The next PM session started by squad start gets the rule; a session already running keeps how it was started until it is started again.\n'
else
  printf 'Board chat is off for this project. The board hooks of a running PM session stop at once; its system prompt keeps the rule until the session is started again.\n'
fi
