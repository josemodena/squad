#!/usr/bin/env bash
# Stop: warn when the session is ending with unsaved work. It warns; it never
# blocks. A session that cannot stop is worse than a session that leaves a
# dirty tree, and the person is the one who decides which it is.
set -uo pipefail

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
hook_input=""
[ -t 0 ] || hook_input="$(timeout 5 cat 2>/dev/null)" || true

# A meeting neither renames the Administrator tab nor posts its handover/commits its files.
if [ -n "${SQUAD_MEETING_ID:-}" ]; then
  :
  exit 0
fi

root="$(git rev-parse --show-toplevel 2>/dev/null || true)"
[ -n "$root" ] || exit 0

settings=""
for candidate in "${SQUAD_SETTINGS:-}" "${CLAUDE_PROJECT_DIR:-}/.claude/squad.local.md" "$root/.claude/squad.local.md"; do
  [ -n "$candidate" ] || continue
  [ -r "$candidate" ] || continue
  settings="$candidate"
  break
done
if [ -z "$settings" ]; then
  printf '{"continue": true}\n'
  exit 0
fi

dirty="$(git -C "$root" status --porcelain 2>/dev/null | wc -l | tr -d ' ')"
[ "${dirty:-0}" -gt 0 ] || exit 0

branch="$(git -C "$root" symbolic-ref --quiet --short HEAD 2>/dev/null || echo 'a detached HEAD')"
message="Squad: $dirty path(s) are unsaved on $branch. Every session ends with the tree committed and pushed. Save with gitw.sh save \"<message>\" -- <paths>, or say why the work is being left."

# Board chat (docs/board-chat.md): the warning is routine to the person, so it
# goes to the model with the next turn's notes instead of onto the screen. If the
# note cannot be written, the person sees it as before.
board=""
# shellcheck source=../../scripts/lib/board.sh
if . "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/lib/board.sh" 2>/dev/null; then
  board="$(board_session_state "$hook_input")" || board=""
fi
if [ -n "$board" ] && [ "$(head -1 "$board/mode" 2>/dev/null)" = on ] \
   && printf -- '- %s\n' "$message" >>"$board/feedback" 2>/dev/null; then
  exit 0
fi

printf '{"continue": true, "suppressOutput": false, "systemMessage": %s}\n' "$(printf '%s' "$message" | python3 -c 'import json,sys;print(json.dumps(sys.stdin.read()))')"
exit 0
