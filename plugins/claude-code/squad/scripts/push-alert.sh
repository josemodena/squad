#!/usr/bin/env bash
# push-alert.sh TEXT: try to send TEXT to the owner's phone as a Claude Code
# push notification, for the conductor's alert (conductor_alert_command).
#
# UNPROVEN: no push from this helper has been delivered yet. It depends on
# Claude Code accepting a push from a background session, and Claude Code
# declined in every trial because it judged the owner active. A declined push
# means nobody is told. Pair it with an alert that does not depend on the
# terminal (the tracker-comment example in docs/guides/claude-code.md).
#
# Claude Code's PushNotification tool is the only way to reach the phone, and
# it sends only from a session with Remote Control active; a headless run
# (claude -p) never sends. So this starts a short background session with
# Remote Control on, the cheapest model and that one tool, asks it to call the
# tool once with the text, reads the tool's own result from the session's
# transcript, then stops and removes the session.
#
# Prints the tool's result and exits 0 only when the tool did not say it was
# not sent. Claude Code decides whether a push goes out: it does not send
# when it judges that the owner is active at the computer, and not when
# "Push when Claude decides" is off in /config. Those results are printed as
# they are, with exit 1, so the conductor's log says so.
#
# The text must be one line of plain prose: it goes into a prompt. The
# conductor stops an alert command after 30 seconds, so this gives up after
# about 25: 10 to start the session, 15 for the tool's result.
#
# Environment:
#   SQUAD_PROJECT_DIR   where the background session runs (the project, which
#                       the harness already trusts); default: the settings'
#                       project
#   SQUAD_ALERT_MODEL   the model (default haiku)
#   SQUAD_CLAUDE        the claude command (default claude)
set -uo pipefail
SQUAD_TOOL="push-alert.sh"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/settings.sh
. "$SCRIPT_DIR/lib/settings.sh"

[ "$#" -eq 1 ] || { printf 'usage: push-alert.sh "one line of text"\n' >&2; exit 2; }
text="$1"
if [ "${#text}" -gt 900 ] || ! [[ "$text" =~ ^[A-Za-z0-9\ .,:\;\'\"\(\)\?\!/_+%@\#-]+$ ]]; then
  printf 'push-alert.sh: the text must be one line of plain prose under 900 characters\n' >&2
  exit 2
fi
command -v jq >/dev/null 2>&1 || { printf 'push-alert.sh: jq is missing\n' >&2; exit 1; }
read -r -a claude <<<"${SQUAD_CLAUDE:-claude}"
project="${SQUAD_PROJECT_DIR:-$(squad_project_dir)}"
cd "$project" 2>/dev/null || { printf 'push-alert.sh: cannot enter %s\n' "$project" >&2; exit 1; }

name="squad-alert-$$-$RANDOM"
prompt="Call the PushNotification tool exactly once, with exactly this text as the message, and do nothing else. Then stop. (Reference $name.) The text: $text"
# The session's transcript is found by that reference, among the files
# written after this mark.
mark="$(mktemp "${TMPDIR:-$HOME/.cache}/squad-alert.XXXXXX" 2>/dev/null)" \
  || { printf 'push-alert.sh: cannot write a marker file\n' >&2; exit 1; }
# No settings sources: no project or user hooks and plugins run in it; only
# the push setting is given.
out="$(timeout 10 "${claude[@]}" --bg --remote-control "$name" --model "${SQUAD_ALERT_MODEL:-haiku}" \
        --setting-sources "" --settings '{"agentPushNotifEnabled":true}' \
        --tools PushNotification --allowedTools PushNotification -- "$prompt" 2>&1)"
id="$(printf '%s\n' "$out" | sed -n 's/.*backgrounded · \([0-9a-f][0-9a-f]*\).*/\1/p' | head -1)"
if [ -z "$id" ]; then
  printf 'push-alert.sh: the background session did not start: %s\n' "$(printf '%s' "$out" | tr '\n' ' ' | cut -c1-200)" >&2
  exit 1
fi
cleanup() { "${claude[@]}" stop "$id" >/dev/null 2>&1; "${claude[@]}" rm "$id" >/dev/null 2>&1; rm -f "$mark"; }
trap cleanup EXIT

# The tool's result, from the session's transcript.
result="" transcript=""
for _ in $(seq 1 15); do
  if [ -z "$transcript" ]; then
    transcript="$(find "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/projects" -maxdepth 2 -name '*.jsonl' -newer "$mark" \
                    -exec grep -lF -- "(Reference $name.)" {} + 2>/dev/null | head -1)"
  fi
  if [ -n "$transcript" ]; then
    result="$(jq -r 'select(.type == "user") | .message.content? | arrays | .[]
                     | select(.type == "tool_result") | (.content | if type == "array" then map(.text? // "") | join(" ") else tostring end)' \
                "$transcript" 2>/dev/null | head -1)"
    [ -n "$result" ] && break
  fi
  sleep 1
done
if [ -z "$result" ]; then
  printf 'push-alert.sh: no result from the notification tool within 15 seconds\n' >&2
  exit 1
fi
printf '%s\n' "$result"
case "$result" in
  *[Nn]ot\ sent*|*[Ee]rror*|*denied*) exit 1 ;;
esac
exit 0
