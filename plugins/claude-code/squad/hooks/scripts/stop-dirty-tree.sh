#!/usr/bin/env bash
# Stop: warn when the session is ending with unsaved work. It warns; it never
# blocks. A session that cannot stop is worse than a session that leaves a
# dirty tree, and the person is the one who decides which it is.
set -uo pipefail

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
input=""
[ -t 0 ] || input="$(timeout 5 cat 2>/dev/null)" || true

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

# With two Project Manager sessions the warning goes to the work session only:
# the management session never changes files, so it could not act on it. The
# role comes from the session's role record; when that cannot be read, the
# session's own role variable decides, so a single or work session never loses it.
if [ "${SQUAD_PM_ROLE:-}" = management ]; then
  PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
  verdict="$(printf '%s' "$input" | timeout 8 python3 "$PLUGIN_ROOT/scripts/pm_sessions.py" _dirty 2>/dev/null)" || verdict=""
  if [ "$verdict" != warn ]; then
    printf '{"continue": true}\n'
    exit 0
  fi
fi

branch="$(git -C "$root" symbolic-ref --quiet --short HEAD 2>/dev/null || echo 'a detached HEAD')"
message="Squad: $dirty path(s) are unsaved on $branch. Every session ends with the tree committed and pushed. Save with gitw.sh save \"<message>\" -- <paths>, or say why the work is being left."

printf '{"continue": true, "suppressOutput": false, "systemMessage": %s}\n' "$(printf '%s' "$message" | python3 -c 'import json,sys;print(json.dumps(sys.stdin.read()))')"
exit 0
