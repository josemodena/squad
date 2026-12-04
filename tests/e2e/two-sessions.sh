#!/usr/bin/env bash
# End-to-end check of pm_sessions: two with a real zellij and a real, signed-in
# Claude Code. Opt-in: never part of tools/test.sh or CI, because it starts
# model sessions and spends turns (Haiku by default; about 30 short turns).
#
#   bash tests/e2e/two-sessions.sh [--keep] [--only CHECKS] [--fresh-home-only] [--skip-fresh-home]
#   (CHECKS: comma-separated numbers, such as 3 or 2,6; E2E_DISABLE_PLUGINS=id,id turns plugins off)
#
# It works only in a throwaway zellij session and a scratch project of its own,
# under SQUAD_E2E_DIR (default ~/.cache/squad-e2e), with its own conductor
# state folder, and deletes them, their transcripts and the zellij sessions at
# the end (--keep leaves them for inspection). It refuses to run when zellij is
# missing or Claude Code is not signed in, and says so; it never skips silently.
# Results: <run folder>/results.json and one line per check on stdout.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
command -v zellij >/dev/null || { echo 'two-sessions e2e: zellij is not on PATH; install it to run this check.' >&2; exit 2; }
command -v claude >/dev/null || { echo 'two-sessions e2e: claude is not on PATH; install Claude Code to run this check.' >&2; exit 2; }
if ! env -u CLAUDECODE -u CLAUDE_CODE_CHILD_SESSION claude auth status >/dev/null 2>&1; then
  echo 'two-sessions e2e: Claude Code is not signed in (claude auth status); sign in, then run this again.' >&2
  exit 2
fi
exec python3 -B "$ROOT/tests/e2e/two_sessions.py" "$@"
