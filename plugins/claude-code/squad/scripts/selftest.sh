#!/usr/bin/env bash
# Mechanical checks over the Squad scripts. No network, no GitHub, no board:
# it builds a scratch repository under TMPDIR with a fake gh on PATH and
# asserts over what the scripts actually print and do.
#
#   bash scripts/selftest.sh
#
# It prints one line per check and ends with a count. Exit 0 when every check
# passed, 1 otherwise.
set -uo pipefail
export SQUAD_CONTINUATION_MODE=legacy

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPTS="$ROOT/scripts"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/squad-selftest-XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

PASS=0
FAIL=0

ok()   { PASS=$((PASS + 1)); printf 'pass  %s\n' "$1"; }
bad()  { FAIL=$((FAIL + 1)); printf 'FAIL  %s\n      %s\n' "$1" "${2:-}"; }

check_contains() {
  local name="$1" haystack="$2" needle="$3"
  case "$haystack" in
    *"$needle"*) ok "$name" ;;
    *) bad "$name" "expected to find: $needle" ;;
  esac
}

check_absent() {
  local name="$1" haystack="$2" needle="$3"
  case "$haystack" in
    *"$needle"*) bad "$name" "did not expect to find: $needle" ;;
    *) ok "$name" ;;
  esac
}

check_equal() {
  local name="$1" got="$2" want="$3"
  if [ "$got" = "$want" ]; then ok "$name"; else bad "$name" "got '$got', wanted '$want'"; fi
}

# --- a fake gh, so nothing reaches the network ------------------------------

mkdir -p "$WORK/bin"
cat > "$WORK/bin/gh" <<'FAKE'
#!/usr/bin/env bash
case "$1 $2" in
  "auth status") exit 0 ;;
  "api graphql")
    if [[ " $* " == *" --input - "* ]]; then
      python3 -c '
import json,os,sys
query=json.load(sys.stdin)["query"]
p=json.load(open(os.environ["FAKE_GH_GRAPHQL"]))["data"]["user"]["projectV2"]
p["updatedAt"]="fixture"
page=lambda nodes: {"nodes":nodes,"pageInfo":{"hasNextPage":False,"endCursor":None}}
if "projectV2(number" in query: data={"user":{"projectV2":p}}
elif "views(first:" in query: data={"node":{"views":page([])}}
elif "items(first:" in query: data={"node":{"items":page([])}}
elif "fields(first:" in query: data={"node":{"fields":page(p["fields"]["nodes"])}}
else: data={"node":{"updatedAt":"fixture"}}
print("HTTP/2.0 200 OK\nx-ratelimit-remaining: "+os.environ.get("FAKE_GH_REMAINING","1000")+"\n\n"+json.dumps({"data":data}))
'
      exit $?
    fi
    # A GraphQL answer can be staged in a file, so a script that reads the
    # board can be checked without a board.
    if [ -n "${FAKE_GH_GRAPHQL:-}" ] && [ -r "$FAKE_GH_GRAPHQL" ]; then
      cat "$FAKE_GH_GRAPHQL"
      exit 0
    fi
    ;;
esac
# A REST answer can be staged too: the endpoint, with / and ? as _, names a file.
if [ "$1" = api ] && [ -n "${FAKE_GH_REST:-}" ]; then
  staged="$FAKE_GH_REST/$(printf '%s' "$2" | tr '/?' '__')"
  if [ -r "$staged" ]; then
    # A --jq filter is applied as gh would; otherwise the raw response.
    filter=""; prev=""
    for a in "$@"; do [ "$prev" != --jq ] || filter="$a"; prev="$a"; done
    if [ -n "$filter" ]; then jq -r "$filter" "$staged"; else printf 'HTTP/2.0 200 OK\n\n'; cat "$staged"; fi
    exit 0
  fi
fi
printf 'fake gh called: %s\n' "$*" >> "$FAKE_GH_LOG"
exit 0
FAKE
chmod +x "$WORK/bin/gh"
export SQUAD_GITHUB_STATE_DIR="$WORK/github-budget"
export SQUAD_RUNTIME_DIR="$WORK/runtime"
export SQUAD_BOARD_BACKUP_DIR="$WORK/board-backups"
export FAKE_GH_LOG="$WORK/gh.log"
: > "$FAKE_GH_LOG"
PATH="$WORK/bin:$PATH"
export PATH

# --- a project with settings ------------------------------------------------

PROJECT="$WORK/project"
mkdir -p "$PROJECT/.claude"
cat > "$PROJECT/.claude/squad.local.md" <<'SETTINGS'
---
repository: someone/some-repo        # a trailing comment must not survive
project_owner: someone
project_number: 9
origin_remote: "file:///does/not/matter"
decider: A Person
decider_label: action-for-decider
chief_of_staff: A Person
chief_of_staff_model: claude-opus-5[1m]
implementer_model: claude-sonnet-5[1m]
reviewer_model: claude-sonnet-5[1m]
clerk_model: claude-haiku-5[1m]
quota_daily_percent: 20
quota_weekly_cap_percent: 60
sprint_hour_utc: 9
tracks: [Alpha, "Beta Gamma"]
owners:
  - A Person
  - The Lead
---

Body text, which the parser must ignore.
SETTINGS
export SQUAD_SETTINGS="$PROJECT/.claude/squad.local.md"

# --- 1. the front matter parser ---------------------------------------------

parsed="$(awk -f "$SCRIPTS/lib/frontmatter.awk" "$SQUAD_SETTINGS")"
check_contains "parser: a scalar"            "$parsed" "SQUAD_REPOSITORY='someone/some-repo'"
check_contains "parser: a quoted scalar"     "$parsed" "SQUAD_ORIGIN_REMOTE='file:///does/not/matter'"
check_contains "parser: an inline list"      "$parsed" "SQUAD_TRACKS='Alpha
Beta Gamma'"
check_contains "parser: a block list"        "$parsed" "SQUAD_OWNERS='A Person
The Lead'"
check_absent   "parser: the body is ignored" "$parsed" "Body text"
check_absent   "parser: a trailing comment is stripped" "$parsed" "a trailing comment"

# --- 2. squad.sh settings and validation ------------------------------------

out="$(bash "$SCRIPTS/squad.sh" settings 2>&1)"
check_contains "settings: the repository"   "$out" "someone/some-repo"
check_contains "settings: the tracks"       "$out" "Alpha, Beta Gamma"
check_contains "settings: the owners"       "$out" "A Person, The Lead"
check_contains "settings: the quota shape"  "$out" "20% a day, 60% a week"
check_contains "settings: the decider"      "$out" "A Person (label action-for-decider)"

models="$(bash "$SCRIPTS/squad.sh" models)"
check_equal "settings: five role models" "$(printf '%s' "$models" | jq 'length')" "5"
check_contains "settings: project manager configured" "$models" '"project-manager"'
check_contains "settings: separate architecture reviewer" "$models" '"architecture-reviewer"'
check_contains "settings: separate engineering reviewer" "$models" '"engineering-reviewer"'

out="$(bash "$SCRIPTS/squad.sh" move 12 Nonsense 2>&1)"; rc=$?
check_contains "move: an unknown status is refused" "$out" "Status must be one of: Backlog, This sprint"
check_equal    "move: and it exits non-zero" "$([ "$rc" -ne 0 ] && echo yes || echo no)" "yes"

out="$(bash "$SCRIPTS/squad.sh" issue "A title" --track Nope --owner "A Person" 2>&1)"
check_contains "issue: an unknown track is refused" "$out" "--track must be one of: Alpha, Beta Gamma"

out="$(bash "$SCRIPTS/squad.sh" issue "A title" --track Alpha --owner "Nobody" 2>&1)"
check_contains "issue: an unknown owner is refused" "$out" "--owner must be one of: A Person, The Lead"

out="$(bash "$SCRIPTS/squad.sh" move 12 "in-progress" 2>&1)"
check_absent   "move: a status given as a slug is accepted" "$out" "Status must be one of"

out="$(bash "$SCRIPTS/squad.sh" issue "A title" --track "beta-gamma" --owner "a-person" --body "x" 2>&1)"
check_absent   "issue: a track and owner given as slugs are accepted" "$out" "must be one of"

out="$(bash "$SCRIPTS/squad.sh" needed-by 12 31-10-2026 2>&1)"
check_contains "needed-by: a bad date is refused" "$out" "The date must read YYYY-MM-DD"

out="$(SQUAD_SETTINGS="$WORK/nothing.md" bash "$SCRIPTS/squad.sh" board 2>&1)"
check_contains "settings: a missing file is named" "$out" "cannot be read"

# Claude Code retires the job runtime by default: metrics says so, a claim refuses.
out="$(cd "$PROJECT" && bash "$SCRIPTS/squad.sh" metrics 2>&1)"
check_contains "job runtime: off by default, metrics says it is retired" "$out" '"retired": true'
out="$(cd "$PROJECT" && bash "$SCRIPTS/squad.sh" checkpoint j1 --file /dev/null 2>&1)"; rc=$?
check_contains "job runtime: checkpoint refuses as retired" "$out" "retired"
check_equal    "job runtime: and exits non-zero" "$([ "$rc" -ne 0 ] && echo yes || echo no)" "yes"

# --- 3. gitw.sh guards ------------------------------------------------------

REPOA="$WORK/repo"
mkdir -p "$REPOA/.claude"
cp "$SQUAD_SETTINGS" "$REPOA/.claude/squad.local.md"
git -C "$REPOA" init -q -b main
git -C "$REPOA" config user.name "Test"
git -C "$REPOA" config user.email "test@example.com"
printf 'one\n' > "$REPOA/file.txt"
git -C "$REPOA" add -A
git -C "$REPOA" commit -q -m "first"

out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" bash "$SCRIPTS/gitw.sh" save "msg" 2>&1)"
check_contains "gitw: save without paths is refused" "$out" "Scoped paths are required"

out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" bash "$SCRIPTS/gitw.sh" save "msg" -- file.txt 2>&1)"
check_contains "gitw: save on main is refused" "$out" "Refusing to commit directly to main"

git -C "$REPOA" checkout -q -b piece-1-x
out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" bash "$SCRIPTS/gitw.sh" save-all "msg" 2>&1)"
check_contains "gitw: save-all with nothing to commit is refused" "$out" "Nothing to commit"

out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" bash "$SCRIPTS/gitw.sh" submit "t" abc 2>&1)"
check_contains "gitw: a non-numeric issue is refused" "$out" "must be digits only"

out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" bash "$SCRIPTS/gitw.sh" status 2>&1)"
check_contains "gitw: status names the branch" "$out" "piece-1-x"

# origin points somewhere else than the settings say
git -C "$REPOA" remote add origin "file://$WORK/elsewhere"
out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" bash "$SCRIPTS/gitw.sh" doctor 2>&1)"
check_contains "gitw: doctor catches the wrong origin" "$out" "the settings say 'file:///does/not/matter'"

# --- 4. the current sprint issue --------------------------------------------

# Three sprint issues, as the board and the bodies would give them back. Only
# one carries a status; the windows are written around the clock so the test
# reads the same at any hour.
sprint_node() {  # number, board status ("" for none), window start, window end
  jq -nc --arg n "$1" --arg status "$2" --arg start "$3" --arg end "$4" '
    {
      number: ($n | tonumber),
      body: "## Sprint window in UTC\n\nStart: \($start)\nEnd: \($end)\n",
      projectItems: { nodes: [ {
        project: { number: 9 },
        fieldValues: { nodes: ( [ {} ]
          + (if $status == "" then [] else [ { name: $status, field: { name: "Status" } } ] end) ) }
      } ] }
    }'
}

fmt() {
  python3 - "$1" <<'PY'
import datetime as d, sys
amount, unit = sys.argv[1].split()
delta = d.timedelta(**{unit: int(amount)})
print((d.datetime.now(d.timezone.utc) + delta).strftime('%a %d %b %Y %H:%M UTC'))
PY
}
NOW_START="$(fmt '-1 hours')"; NOW_END="$(fmt '+1 hours')"
PAST_START="$(fmt '-8 days')"; PAST_END="$(fmt '-1 days')"
NEXT_START="$(fmt '+1 days')"; NEXT_END="$(fmt '+8 days')"

# #102 is In progress, #103 is the newest, and it is #101 whose window contains
# now. The board must win over both.
{ sprint_node 103 ""            "$PAST_START" "$PAST_END"
  sprint_node 102 "In progress" "$NEXT_START" "$NEXT_END"
  sprint_node 101 ""            "$NOW_START"  "$NOW_END"
} | jq -sc '{data: {repository: {issues: {nodes: .}}}}' > "$WORK/sprint-board.json"

# The same three with nothing In progress, so the window decides.
{ sprint_node 103 "" "$PAST_START" "$PAST_END"
  sprint_node 102 "" "$NEXT_START" "$NEXT_END"
  sprint_node 101 "" "$NOW_START"  "$NOW_END"
} | jq -sc '{data: {repository: {issues: {nodes: .}}}}' > "$WORK/sprint-window.json"

# And with neither rule answering.
{ sprint_node 103 "" "$PAST_START" "$PAST_END"
  sprint_node 102 "" "$NEXT_START" "$NEXT_END"
  sprint_node 101 "" "$PAST_START" "$PAST_END"
} | jq -sc '{data: {repository: {issues: {nodes: .}}}}' > "$WORK/sprint-none.json"

out="$(FAKE_GH_GRAPHQL="$WORK/sprint-board.json" bash "$SCRIPTS/squad.sh" sprint-issue 2>&1)"
check_equal "sprint issue: the In progress one, not the newest" "$out" "102"

if date -u -d 'now' +%s >/dev/null 2>&1; then
  out="$(FAKE_GH_GRAPHQL="$WORK/sprint-window.json" bash "$SCRIPTS/squad.sh" sprint-issue 2>&1)"
  check_equal "sprint issue: the window decides when the board is silent" "$out" "101"

  out="$(FAKE_GH_GRAPHQL="$WORK/sprint-none.json" bash "$SCRIPTS/squad.sh" sprint-issue 2>&1)"; rc=$?
  check_contains "sprint issue: with neither rule it asks for one" "$out" "Name it with --issue"
  check_equal    "sprint issue: and it exits non-zero" "$([ "$rc" -ne 0 ] && echo yes || echo no)" "yes"
else
  printf 'skip  sprint issue: window parsing requires GNU date (Linux runtime target)\n'
fi

# --- 5. the hand-over -------------------------------------------------------

out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" \
  bash "$SCRIPTS/handover.sh" --dry-run --in-flight "one agent" --next "do a thing" --waits "17:00 UTC")"
check_contains "handover: the marker is the first line" "$(printf '%s' "$out" | head -1)" "<!-- handover -->"
check_contains "handover: state of the tree"   "$out" "## State of the tree"
check_contains "handover: agents in flight"    "$out" "## Agents in flight"
check_contains "handover: next actions"        "$out" "## Next actions in order"
check_contains "handover: waits"               "$out" "## Waits"
check_contains "handover: the branch is read"  "$out" "piece-1-x"
check_contains "handover: what was passed in"  "$out" "one agent"

out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" bash "$SCRIPTS/handover.sh" --dry-run)"
check_absent   "handover: with nothing passed and no board it never claims no agent runs" "$out" "None. No agent is running."
check_contains "handover: it says the in-flight list was not read" "$out" "Not read: nothing was passed in and the board could not be read"
check_contains "handover: an empty next-actions section says so" "$out" "None recorded."

out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" \
  FAKE_GH_GRAPHQL="$WORK/sprint-board.json" bash "$SCRIPTS/handover.sh" --dry-run)"
check_contains "handover: the header names the current sprint issue" "$out" "sprint issue #102"

# --- 6. the quota -----------------------------------------------------------

# The per-model meters live in a second usage file. Point it at nothing so the
# checks below read the all-models meter alone, whatever this machine holds.
export SQUAD_MODEL_USAGE_FILE="$WORK/no-model-usage.json"

cat > "$WORK/usage.json" <<USAGE
{"captured_at": $(date -u +%s), "seven_day": {"used_percentage": 10.0, "resets_at": $(( $(date -u +%s) + 4 * 86400 ))}}
USAGE
out="$(SQUAD_USAGE_FILE="$WORK/usage.json" "$SCRIPTS/claude-quota" --json 2>&1)"
check_contains "quota: the daily percentage comes from the settings" "$out" '"daily": 20.0'
check_contains "quota: the cap comes from the settings"              "$out" '"cap": 60.0'

out="$(SQUAD_USAGE_FILE="$WORK/usage.json" SQUAD_QUOTA_FORCE=suspend "$SCRIPTS/claude-quota" 2>&1)"; rc=$?
check_contains "quota: the verdict can be forced"    "$out" "suspend:"
check_equal    "quota: a forced suspend exits 1"     "$rc" "1"

out="$(SQUAD_USAGE_FILE="$WORK/nothing.json" "$SCRIPTS/claude-quota" 2>&1)"; rc=$?
check_contains "quota: a missing reading says so"    "$out" "missing:"
check_equal    "quota: and exits 3"                  "$rc" "3"

# The skills run it as "bash .../claude-quota"; that must print what a direct run prints.
direct="$(SQUAD_USAGE_FILE="$WORK/usage.json" "$SCRIPTS/claude-quota" 2>&1)"
viabash="$(SQUAD_USAGE_FILE="$WORK/usage.json" bash "$SCRIPTS/claude-quota" 2>&1)"; rc=$?
check_equal    "quota: run with bash it exits 0"           "$rc" "0"
check_equal    "quota: run with bash it prints the same line" "$viabash" "$direct"

# Two meters: all models at 70 and Fable at 90, on the last day of the window,
# under a 14% a day and 85% a week rule. All models alone would run; Fable is
# the tighter meter, so the verdict is to wait.
cat > "$WORK/quota-two.md" <<'TWO'
---
quota_daily_percent: 14
quota_weekly_cap_percent: 85
sprint_hour_utc: 17
---
TWO
now_ts="$(date -u +%s)"
reset_ts=$(( now_ts + 43200 ))
reset_iso="$(date -u -d "@$reset_ts" '+%Y-%m-%dT%H:%M:%S+00:00')"
cat > "$WORK/usage-two.json" <<USAGE
{"captured_at": $now_ts, "seven_day": {"used_percentage": 70.0, "resets_at": $reset_ts}}
USAGE
cat > "$WORK/model-usage.json" <<USAGE
{"sessionUsage": 3, "weeklyUsage": 70, "weeklyResetAt": "$reset_iso", "fableUsage": 90, "fableResetAt": "$reset_iso"}
USAGE
out="$(SQUAD_SETTINGS="$WORK/quota-two.md" SQUAD_USAGE_FILE="$WORK/usage-two.json" \
  SQUAD_MODEL_USAGE_FILE="$WORK/model-usage.json" "$SCRIPTS/claude-quota" 2>&1)"; rc=$?
check_contains "quota: the all-models meter has its own line" "$out" "all models: weekly 70.0% used"
check_contains "quota: the Fable meter has its own line"      "$out" "Fable: weekly 90.0% used"
check_contains "quota: the verdict comes from the tighter meter" "$(printf '%s' "$out" | head -1)" "suspend: Fable is the tighter meter"
check_equal    "quota: Fable at 90 against 70 waits (exit 1)" "$rc" "1"

# With room on both, the tighter meter still names itself and the run goes on.
sed -i 's/"fableUsage": 90/"fableUsage": 75/' "$WORK/model-usage.json"
out="$(SQUAD_SETTINGS="$WORK/quota-two.md" SQUAD_USAGE_FILE="$WORK/usage-two.json" \
  SQUAD_MODEL_USAGE_FILE="$WORK/model-usage.json" "$SCRIPTS/claude-quota" 2>&1)"; rc=$?
check_contains "quota: room on both meters runs" "$(printf '%s' "$out" | head -1)" "run: Fable is the tighter meter"
check_equal    "quota: and exits 0" "$rc" "0"

# Since Claude Code 2.1.299 a reading can be above 100; that is exhausted, never wrapped.
sed -i 's/"fableUsage": 75/"fableUsage": 104/' "$WORK/model-usage.json"
out="$(SQUAD_SETTINGS="$WORK/quota-two.md" SQUAD_USAGE_FILE="$WORK/usage-two.json" \
  SQUAD_MODEL_USAGE_FILE="$WORK/model-usage.json" "$SCRIPTS/claude-quota" --json 2>&1)"
check_contains "quota: a meter above 100 is the provider limit" "$out" '"reason": "provider-limit"'
check_contains "quota: and is kept as read"                     "$out" '"used": 104.0'

# The sprint quota note records both meters, from the plugin's own reader.
printf '#!/usr/bin/env bash\necho "usage summary"\n' > "$WORK/bin/claude-usage"; chmod +x "$WORK/bin/claude-usage"
: > "$FAKE_GH_LOG"
SQUAD_USAGE_FILE="$WORK/usage-two.json" SQUAD_MODEL_USAGE_FILE="$WORK/model-usage.json" \
  bash "$SCRIPTS/squad.sh" quota-note 7 >/dev/null 2>&1
out="$(cat "$FAKE_GH_LOG")"
check_contains "quota note: records the all-models meter" "$out" "all models: weekly 70.0% used"
check_contains "quota note: records the Fable meter"      "$out" "Fable: weekly 104.0% used"

# --- 7. the hooks -----------------------------------------------------------

out="$(cd "$WORK" && SQUAD_SETTINGS="" CLAUDE_PROJECT_DIR="$WORK/none" bash "$ROOT/hooks/scripts/session-start.sh" 2>&1)"
check_contains "session start: a quota line is always printed" "$out" "quota: "
check_contains "session start: no settings is said plainly"    "$out" "Run /squad:init"

# Since Claude Code 2.1.299 a Stop the hook cannot be handed, or whose answer
# cannot be read, is refused: the session cannot stop. Every path drains its
# input and answers with nothing or with valid JSON.
big_input() { head -c 300000 /dev/zero | tr '\0' 'x'; }
for mode in meeting plain; do
  meeting=""; [ "$mode" = meeting ] && meeting="m-1"
  out="$(cd "$REPOA" && { big_input | SQUAD_MEETING_ID="$meeting" bash "$ROOT/hooks/scripts/stop-dirty-tree.sh"; echo "rc=${PIPESTATUS[0]}"; } 2>&1)"
  check_contains "stop hook ($mode): it is handed its whole input" "$out" "rc=0"
done

# A meeting session records its own session id from the hook's input.
mkdir -p "$WORK/meeting-rec"
printf '{"id": "m-1", "kind": "planning"}' > "$WORK/meeting-rec/planning.json"
(cd "$WORK" && printf '{"session_id": "12345678-1234-4234-8234-123456789abc"}' \
  | SQUAD_MEETING_ID=m-1 SQUAD_MEETING_RECORD="$WORK/meeting-rec/planning.json" \
    bash "$ROOT/hooks/scripts/session-start.sh" >/dev/null 2>&1)
check_contains "session start: a meeting session records its session id" \
  "$(cat "$WORK/meeting-rec/planning.json")" "12345678-1234-4234-8234-123456789abc"

out="$(cd "$REPOA" && printf '{}' | bash "$ROOT/hooks/scripts/stop-dirty-tree.sh" 2>&1)"
check_equal "stop hook: a clean tree says nothing" "$out" ""

printf 'two\n' > "$REPOA/file.txt"
out="$(cd "$REPOA" && printf '{}' | bash "$ROOT/hooks/scripts/stop-dirty-tree.sh" 2>&1)"
if printf '%s' "$out" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d["continue"] is True and "unsaved" in d["systemMessage"] else 1)'; then
  ok "stop hook: a dirty tree warns in valid JSON and does not block"
else
  bad "stop hook: a dirty tree warns in valid JSON and does not block" "$out"
fi

# The compaction guard fails closed: a PreCompact hook that cannot start, times
# out or exits oddly blocks the compaction, so the hand-over is never skipped
# silently (Claude Code 2.1.295). The Stop hook warns and never blocks, so it
# stays fail-open; 2.1.295 does not block a stop on a failed hook anyway.
got="$(jq -r '[.hooks.PreCompact[].hooks[] | select(.command | test("/pre-compact[.]sh")) | .onFailure] | unique | join(",")' "$ROOT/hooks/hooks.json")"
check_equal "hooks: PreCompact declares onFailure block" "$got" "block"
# The board chat steer is advice to the summary: a failure must never block it.
got="$(jq -r '[.hooks.PreCompact[].hooks[] | select(.command | test("/board-precompact[.]sh")) | .onFailure // "none"] | unique | join(",")' "$ROOT/hooks/hooks.json")"
check_equal "hooks: the board chat PreCompact stays fail-open" "$got" "none"
# Exactly these two, each in its own entry: a third hook or a merged entry would
# change what the summary is told and whether a failure blocks.
got="$(jq -r '[.hooks.PreCompact[] | [.hooks[].command | sub(".*/"; "")] | join("+")] | join(" ")' "$ROOT/hooks/hooks.json")"
check_equal "hooks: PreCompact runs exactly pre-compact.sh and board-precompact.sh" "$got" "pre-compact.sh board-precompact.sh"
for event in Stop StopFailure SessionStart SessionEnd; do
  got="$(jq -r --arg e "$event" '[.hooks[$e][].hooks[].onFailure // "none"] | unique | join(",")' "$ROOT/hooks/hooks.json")"
  check_equal "hooks: $event stays fail-open" "$got" "none"
done
# A failed turn runs StopFailure, not Stop: the activity record and the board
# chat failure record, each in its own entry, for every error kind.
got="$(jq -r '[.hooks.StopFailure[] | (.matcher // "*") + ":" + ([.hooks[].command | sub(".*/"; "")] | join("+"))] | join(" ")' "$ROOT/hooks/hooks.json")"
check_equal "hooks: StopFailure runs exactly activity.sh and board-failure.sh" "$got" "*:activity.sh *:board-failure.sh"

# --- 7b. the conductor ------------------------------------------------------

# A fake zellij, so the decisions can be checked without a multiplexer. It
# records what it was asked to do and answers with the tab names staged in
# FAKE_ZELLIJ_TABS.
cat > "$WORK/bin/zellij" <<'FAKE'
#!/usr/bin/env bash
printf 'zellij %s\n' "$*" >> "$FAKE_ZELLIJ_LOG"
args="$*"
case "$args" in
  *"new-tab --help"*) printf "INITIAL_COMMAND\n" ;;
  # The Project Manager launcher reads panes and clients and gets a tab id back.
  *"list-panes --json"*) printf '[]\n' ;;
  *"list-clients"*) printf 'CLIENT_ID ZELLIJ_PANE_ID RUNNING_COMMAND\n' ;;
  *"action new-tab "*) printf '7\n' ;;
  *"list-sessions"*)
    if [ -n "${FAKE_ZELLIJ_LIST_FAILS:-}" ]; then
      printf '%s' "${FAKE_ZELLIJ_LIST_OUTPUT:-}"
      exit "$FAKE_ZELLIJ_LIST_FAILS"
    fi
    printf '%s\n' "${FAKE_ZELLIJ_SESSION:-claude}"
    ;;
  *"query-tab-names"*)
    # A multiplexer that cannot answer prints nothing and fails, which is what
    # makes the exit status the only thing that tells the two cases apart.
    [ -z "${FAKE_ZELLIJ_QUERY_FAILS:-}" ] || exit 1
    printf '%s\n' ${FAKE_ZELLIJ_TABS:-}
    ;;
esac
exit 0
FAKE
chmod +x "$WORK/bin/zellij"
printf '#!/bin/sh\n[ "${1:-}" != --version ] || echo "2.1.336 (Claude Code)"\nexit 0\n' > "$WORK/bin/claude"
chmod +x "$WORK/bin/claude"

export FAKE_ZELLIJ_LOG="$WORK/zellij.log"
CONDUCTOR_LOG="$WORK/conductor.log"
CONDUCTOR_STATE="$WORK/conductor-state"
mkdir -p "$CONDUCTOR_STATE"

conductor() {
  # Each fixture simulates a new terminal session after prior work ended.
  rm -rf "$CONDUCTOR_STATE/runtime/meetings" "$CONDUCTOR_STATE/runtime/pm"
  : > "$CONDUCTOR_LOG"
  : > "$FAKE_ZELLIJ_LOG"
  (
    cd "$REPOA" || exit 1
    SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" \
    SQUAD_SCRATCH_ROOT="$CONDUCTOR_STATE" \
    SQUAD_RUNTIME_DIR="$CONDUCTOR_STATE/runtime" \
    SQUAD_CONDUCTOR_LOG="$CONDUCTOR_LOG" \
    SQUAD_CONDUCTOR_COOLDOWN=0 \
    "$@" bash "$SCRIPTS/conductor.sh" --issue 99 >/dev/null 2>&1
  )
  cat "$CONDUCTOR_LOG"
}

handover_with() {
  printf '<!-- handover -->\n\n## Agents in flight\n\nNone. No agent is running.\n\n## Next actions in order\n\n%s\n\n## Waits\n\nNone.\n' "$1"
}

# The same, with the header line the hand-over writes, dated $1 seconds ago.
handover_written() {
  printf '<!-- handover -->\n**Hand-over, %s, sprint issue #99**\n\n## Agents in flight\n\nNone.\n\n## Next actions in order\n\ndo a thing\n\n## Waits\n\nNone.\n' \
    "$(date -u -d "@$(( $(date -u +%s) - $1 ))" '+%Y-%m-%d %H:%M UTC')"
}

# The tab name is the Chief of Staff's name, taken from the settings.
out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" bash "$SCRIPTS/squad.sh" settings 2>&1)"
check_contains "conductor: the tab is named after the Chief of Staff" "$out" "tab a-person"

out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run FAKE_ZELLIJ_TABS="a-person" \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
check_contains "conductor: a live session stops it" "$out" "session alive"

# The skip line carries how long the tab has been seen alive, so a tab
# orphaned by a hard kill (seen alive for a long time) reads differently from
# a session that has just become busy.
printf '%s\n' "$(( $(date -u +%s) - 500 ))" > "$CONDUCTOR_STATE/conductor.alive_since"
out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run FAKE_ZELLIJ_TABS="a-person" \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
if [[ "$out" =~ seen\ alive\ for\ ([0-9]+)s ]]; then
  duration="${BASH_REMATCH[1]}"
  # Allow a second or two of slack for the subprocesses this test runs
  # through; the point is that it reflects the stamp, not stopwatch
  # precision.
  if [ "$duration" -ge 500 ] && [ "$duration" -le 505 ]; then
    ok "conductor: the duration reflects the first-seen stamp"
  else
    bad "conductor: the duration reflects the first-seen stamp" "got ${duration}s, wanted about 500s"
  fi
else
  bad "conductor: the duration reflects the first-seen stamp" "no duration in: $out"
fi
rm -f "$CONDUCTOR_STATE/conductor.alive_since"

# An unreadable multiplexer must read as alive. The tab is there; the query
# fails; nothing may start.
out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run FAKE_ZELLIJ_TABS="a-person" \
  FAKE_ZELLIJ_QUERY_FAILS=1 \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
check_contains "conductor: an unreadable tab query stops it" "$out" "could not read the tabs of session"
check_absent   "conductor: and starts nothing"               "$(cat "$FAKE_ZELLIJ_LOG")" "new-tab"

# An unlistable multiplexer fails closed the same way: the tab is staged as
# though present, but list-sessions itself cannot even be asked (here, exit 2
# with no "No active zellij sessions found." on its output).
out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run FAKE_ZELLIJ_TABS="a-person" \
  FAKE_ZELLIJ_LIST_FAILS=2 \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
check_contains "conductor: an unlistable multiplexer stops it" "$out" "could not list the sessions of the multiplexer"
check_absent   "conductor: and starts nothing either"          "$(cat "$FAKE_ZELLIJ_LOG")" "new-tab"

out="$(conductor env SQUAD_CONDUCTOR_QUOTA=suspend \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
check_contains "conductor: a suspended quota stops it" "$out" "quota: suspend"

out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'None recorded. The next session picks the next piece from the board.')")"
check_contains "conductor: the default next-action text is no action" "$out" "records none"

touch "$CONDUCTOR_STATE/conductor.hold"
out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
check_contains "conductor: the hold file stops it" "$out" "hold: set by hand"
rm -f "$CONDUCTOR_STATE/conductor.hold"

# A hold whose end time is not a number fails closed: it still stops a start.
printf '{"reason": "release freeze", "until": "soon"}\n' > "$CONDUCTOR_STATE/conductor.hold"
out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
check_contains "conductor: a malformed hold still stops it" "$out" "counts as in force"
check_absent   "conductor: and starts nothing"              "$(cat "$FAKE_ZELLIJ_LOG")" "new-tab"
rm -f "$CONDUCTOR_STATE/conductor.hold"

# A hold set with squad.sh carries its reason into the log, is shown by
# settings, and stops a live session being woken as well as a new one starting.
(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" SQUAD_SCRATCH_ROOT="$CONDUCTOR_STATE" \
  bash "$SCRIPTS/squad.sh" hold "waiting for the decider" >/dev/null 2>&1)
out="$(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" SQUAD_SCRATCH_ROOT="$CONDUCTOR_STATE" \
  bash "$SCRIPTS/squad.sh" settings 2>&1)"
check_contains "hold: settings shows it" "$out" "hold:          waiting for the decider (until released)"
out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run FAKE_ZELLIJ_TABS="a-person" \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
check_equal "conductor: a live session under a hold logs one line" "$(printf '%s\n' "$out" | wc -l | tr -d ' ')" "1"
check_contains "conductor: and that line is the hold" "$out" "skip    hold: waiting for the decider"
(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" SQUAD_SCRATCH_ROOT="$CONDUCTOR_STATE" \
  bash "$SCRIPTS/squad.sh" release >/dev/null 2>&1)
check_absent "hold: release removes it" "$(ls "$CONDUCTOR_STATE")" "conductor.hold"

# A live session the hooks have not reported on yet is never typed into.
out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run FAKE_ZELLIJ_TABS="a-person" \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
check_equal "conductor: a live session logs one line" "$(printf '%s\n' "$out" | wc -l | tr -d ' ')" "1"
check_absent "conductor: and types nothing" "$(cat "$FAKE_ZELLIJ_LOG")" "paste"

# The one-shot wake for a session the conductor knows nothing about skips, in one line.
: > "$CONDUCTOR_LOG"
(cd "$REPOA" && SQUAD_SETTINGS="$REPOA/.claude/squad.local.md" SQUAD_SCRATCH_ROOT="$CONDUCTOR_STATE" \
  SQUAD_CONDUCTOR_LOG="$CONDUCTOR_LOG" FAKE_ZELLIJ_TABS="a-person" \
  bash "$SCRIPTS/conductor.sh" --scheduled no-such-session >/dev/null 2>&1)
out="$(cat "$CONDUCTOR_LOG")"
check_equal "conductor: a scheduled wake logs one line" "$(printf '%s\n' "$out" | wc -l | tr -d ' ')" "1"
check_contains "conductor: and starts nothing" "$out" "skip"

if date -u -d '@0' '+%Y' >/dev/null 2>&1; then
  # A start that left no hand-over behind must not be repeated every ten minutes.
  # The stamp is newer than the hand-over, so the last session wrote nothing.
  date -u +%s > "$CONDUCTOR_STATE/conductor.started"
  out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run \
    SQUAD_CONDUCTOR_HANDOVER="$(handover_written 600)")"
  check_contains "conductor: a start that left no hand-over backs off" "$out" "last start left no hand-over: backing off"

  # An hour later it tries again.
  printf '%s\n' "$(( $(date -u +%s) - 4000 ))" > "$CONDUCTOR_STATE/conductor.started"
  out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run \
    SQUAD_CONDUCTOR_HANDOVER="$(handover_written 5000)")"
  check_contains "conductor: the backoff ends after an hour" "$out" '"action": "opened"'

  # A hand-over written since the last start clears it at once.
  date -u +%s > "$CONDUCTOR_STATE/conductor.started"
  out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run \
    SQUAD_CONDUCTOR_HANDOVER="$(handover_written -120)")"
  check_contains "conductor: a newer hand-over clears the backoff" "$out" '"action": "opened"'
  rm -f "$CONDUCTOR_STATE/conductor.started"
else
  printf 'skip  conductor: restart backoff parsing requires GNU date (Linux runtime target)\n'
fi

out="$(conductor env SQUAD_CONDUCTOR_QUOTA=run \
  SQUAD_CONDUCTOR_HANDOVER="$(handover_with 'do a thing')")"
check_contains "conductor: otherwise it starts a session" "$out" '"action": "opened"'
check_contains "conductor: selects PM model" "$(cat "$CONDUCTOR_STATE/runtime/pm/single.json")" '"model": "fable"'
zlog="$(cat "$FAKE_ZELLIJ_LOG")"
check_contains "conductor: it opens a tab of that name"   "$zlog" "new-tab --name a-person"
check_contains "conductor: running the harness command"   "$zlog" "pm_sessions.py _run single"
check_absent   "conductor: and never kills anything"      "$zlog" "action close-tab"

# --- 7d. the sprint sets both board fields ----------------------------------

# One staged GraphQL answer serves both the project query and the item query,
# so "sprint" can run end to end against the fake gh.
cat > "$WORK/project.json" <<'STAGED'
{
  "data": {
    "user": {
      "projectV2": {
        "id": "PRJ",
        "title": "A board",
        "url": "https://example.invalid",
        "fields": { "nodes": [
          { "id": "F_SPRINT", "name": "Sprint", "options": [
            { "id": "OPT2", "name": "Sprint 2 (19 to 26 Sep 2026)" },
            { "id": "OPT1", "name": "Sprint 1" } ] },
          { "id": "F_ITER", "name": "Iteration", "configuration": {
            "iterations": [
              { "id": "IT10", "title": "Sprint 10", "startDate": "2026-11-21", "duration": 7 },
              { "id": "ITSHORT", "title": "Sprint", "startDate": "2026-09-19", "duration": 7 },
              { "id": "IT2",  "title": "Sprint 2",  "startDate": "2026-09-19", "duration": 7 } ],
            "completedIterations": [
              { "id": "IT1", "title": "Sprint 1", "startDate": "2026-09-12", "duration": 7 } ] } }
        ] }
      }
    },
    "repository": { "issue": { "projectItems": { "nodes": [
      { "id": "ITEM", "project": { "id": "PRJ" } } ] } } }
  }
}
STAGED

: > "$FAKE_GH_LOG"
out="$(FAKE_GH_GRAPHQL="$WORK/project.json" bash "$SCRIPTS/squad.sh" sprint 12 "Sprint 2 (19 to 26 Sep 2026)" 2>&1)"
ghlog="$(cat "$FAKE_GH_LOG")"
check_contains "sprint: it says which sprint"     "$out" "issue #12 is in sprint Sprint 2 (19 to 26 Sep 2026)"
check_contains "sprint: and which iteration"      "$out" "issue #12 is in iteration Sprint 2"
check_contains "sprint: the single-select is set" "$ghlog" "--field-id F_SPRINT --single-select-option-id OPT2"
check_contains "sprint: the iteration too"        "$ghlog" "--field-id F_ITER --iteration-id IT2"
check_absent   "sprint: not the one it merely prefixes" "$ghlog" "--iteration-id IT10"
check_absent   "sprint: nor the shorter prefix match 'Sprint'" "$ghlog" "--iteration-id ITSHORT"

: > "$FAKE_GH_LOG"
out="$(FAKE_GH_GRAPHQL="$WORK/project.json" bash "$SCRIPTS/squad.sh" sprint 12 "Sprint 1" 2>&1)"
check_contains "sprint: a completed iteration still matches" "$out" "issue #12 is in iteration Sprint 1"

cat > "$WORK/no-iteration.json" <<'STAGED'
{
  "data": {
    "user": {
      "projectV2": {
        "id": "PRJ", "title": "A board", "url": "https://example.invalid",
        "fields": { "nodes": [
          { "id": "F_SPRINT", "name": "Sprint", "options": [
            { "id": "OPT2", "name": "Sprint 2" } ] } ] }
      }
    },
    "repository": { "issue": { "projectItems": { "nodes": [
      { "id": "ITEM", "project": { "id": "PRJ" } } ] } } }
  }
}
STAGED
out="$(FAKE_GH_GRAPHQL="$WORK/no-iteration.json" bash "$SCRIPTS/squad.sh" sprint 12 "Sprint 2" 2>&1)"
check_contains "sprint: a board with no iteration field still works" "$out" "issue #12 is in sprint Sprint 2"
check_contains "sprint: and says the field is missing"               "$out" 'no "Iteration" field'

# --- 7e. place sets a card's fields in one call ------------------------------

out="$(bash "$SCRIPTS/squad.sh" place 12 2>&1)"; rc=$?
check_contains "place: it needs a field to set" "$out" "place needs --sprint, --status or --estimate"
out="$(bash "$SCRIPTS/squad.sh" place 12 --status Nowhere 2>&1)"
check_contains "place: an unknown status is refused before any read" "$out" "Status must be one of"
out="$(bash "$SCRIPTS/squad.sh" place 12 --estimate two 2>&1)"
check_contains "place: the estimate is a number" "$out" "--estimate must be a number"

# --- 7f. merge refuses without a verdict ------------------------------------

mkdir -p "$WORK/rest"
printf '{"state":"open","head":{"sha":"%s"},"labels":[],"body":"Closes #12"}' "$(printf 'b%.0s' $(seq 40))" \
  > "$WORK/rest/repos_someone_some-repo_pulls_5"
printf '[{"body":"Looks fine to me."}]' > "$WORK/rest/repos_someone_some-repo_issues_5_comments_per_page=100"
: > "$FAKE_GH_LOG"
out="$(cd "$PROJECT" && FAKE_GH_REST="$WORK/rest" bash "$SCRIPTS/squad.sh" merge 5 12 2>&1)"; rc=$?
check_contains "merge: a PR with no verdict comment is refused" "$out" "merge refused: PR #5 has no Reviewer verdict comment"
check_equal    "merge: and it exits non-zero" "$rc" "1"
check_absent   "merge: nothing is merged" "$(cat "$FAKE_GH_LOG")" "pr merge"

# --- 7g. merge carries on with the close-out when a step fails after it -----

head40="$(printf 'b%.0s' $(seq 40))"
printf '{"state":"open","merged":true,"head":{"sha":"%s"},"labels":[{"name":"review:passed"}],"body":"Closes #12\\n\\nCloses #13"}' \
  "$head40" > "$WORK/rest/repos_someone_some-repo_pulls_5"
printf '[{"body":"<!-- squad-review-passed:%s -->\\nVerdict: merge. Reviewed head %s."}]' "$head40" "$head40" \
  > "$WORK/rest/repos_someone_some-repo_issues_5_comments_per_page=100"
for n in 12 13; do
  printf '{"number":%s,"body":"The plan."}' "$n" > "$WORK/rest/repos_someone_some-repo_issues_$n"
  printf '[]' > "$WORK/rest/repos_someone_some-repo_issues_${n}_comments_per_page=100"
done
: > "$FAKE_GH_LOG"
# The project is no git checkout, so finish fails; the staged PR says GitHub
# merged it, and the board cannot be read, so the move of #13 fails too.
out="$(cd "$PROJECT" && FAKE_GH_REST="$WORK/rest" SQUAD_WRITE_PAUSE=0 bash "$SCRIPTS/squad.sh" merge 5 12 2>&1)"; rc=$?
check_contains "merge: a failed card move after the merge is reported" "$out" "#13 did not move to Done"
check_contains "merge: the close-out is still posted" "$(cat "$FAKE_GH_LOG")" "issue comment 12"
check_equal    "merge: and it exits non-zero at the end" "$rc" "1"

# --- 7h. issue checks the rate budget first and writes Why, What, How ---------

: > "$FAKE_GH_LOG"
out="$(FAKE_GH_GRAPHQL="$WORK/project.json" FAKE_GH_REMAINING=5 bash "$SCRIPTS/squad.sh" issue "A title" --track Alpha --owner "A Person" 2>&1)"; rc=$?
check_contains "issue: a low rate budget is refused" "$out" "budget"
check_absent   "issue: and no issue is created" "$(cat "$FAKE_GH_LOG")" "issue create"
: > "$FAKE_GH_LOG"
FAKE_GH_GRAPHQL="$WORK/project.json" bash "$SCRIPTS/squad.sh" issue "A title" --track Alpha --owner "A Person" >/dev/null 2>&1
check_equal    "issue: with no body it writes the piece template's three headings in order" \
  "$(grep -o '## [A-Za-z]*' "$FAKE_GH_LOG" | tr '\n' ' ')" "## Why ## What ## How "

# --- 7c. housekeeping and the release review --------------------------------

if find "$WORK" -maxdepth 0 -newermt '-1 hour' -printf '' >/dev/null 2>&1; then
# A repository of its own, so that the live run can only ever delete inside it.
HK="$WORK/housekeeping"
mkdir -p "$HK/repo" "$HK/scratch" "$HK/transcripts"
(
  cd "$HK/repo"
  git init -q -b main .
  git config user.name "A Person"
  git config user.email "a@example.invalid"
  printf 'one\n' > file.txt
  git add file.txt
  git commit -q -m "first"
  git checkout -q -b piece-900-merged
  git checkout -q main
) >/dev/null 2>&1

mkdir -p "$HK/scratch/piece-901-gone" "$HK/scratch/piece-902-live" \
         "$HK/scratch/chore-901-gone" "$HK/scratch/review-keep-me" "$HK/scratch/bootstrap"
printf 'x\n' > "$HK/scratch/piece-901-gone/x"
printf 'x\n' > "$HK/scratch/chore-901-gone/x"
printf 'x\n' > "$HK/scratch/review-keep-me/x"
printf 'x\n' > "$HK/scratch/bootstrap/x"
printf 'x\n' > "$HK/scratch/piece-902-live/x"
: > "$HK/scratch/conductor.hold"
touch -d "3 days ago" "$HK/scratch/piece-901-gone/x" "$HK/scratch/piece-901-gone" \
                      "$HK/scratch/chore-901-gone/x" "$HK/scratch/chore-901-gone" \
                      "$HK/scratch/review-keep-me/x" "$HK/scratch/review-keep-me" \
                      "$HK/scratch/bootstrap/x" "$HK/scratch/bootstrap"

# A candidate directory with no branch anywhere, but holding a git worktree of
# its own (not one the outer repo's "git worktree list" knows about, such as a
# nested checkout). Otherwise dead and old enough to be a candidate, it must
# still be kept.
mkdir -p "$HK/scratch/piece-903-nested/.git"
printf 'x\n' > "$HK/scratch/piece-903-nested/x"
touch -d "3 days ago" "$HK/scratch/piece-903-nested/x" "$HK/scratch/piece-903-nested/.git" \
                      "$HK/scratch/piece-903-nested"
printf 'old transcript\n' > "$HK/transcripts/old.jsonl"
touch -d "40 days ago" "$HK/transcripts/old.jsonl"

hk() {
  ( cd "$HK/repo" && bash "$SCRIPTS/housekeeping.sh" \
      --scratch-root "$HK/scratch" --transcripts "$HK/transcripts" \
      --scratch-age-hours 1 --transcript-days 14 --skip-docker "$@" 2>&1 )
}

out="$(hk --dry-run)"
check_contains "housekeeping: a dry run says so"             "$out" "nothing is deleted"
check_contains "housekeeping: a merged branch is a candidate" "$out" "would delete piece-900-merged"
check_contains "housekeeping: a dead scratch directory too"   "$out" "would delete piece-901-gone"
check_contains "housekeeping: and a dead chore directory"     "$out" "would delete chore-901-gone"
check_contains "housekeeping: recent scratch is kept"         "$out" "kept piece-902-live"
check_contains "housekeeping: a directory holding a git worktree is kept" \
  "$out" "kept piece-903-nested: it holds a git worktree"
check_absent   "housekeeping: a review directory is not a candidate" "$out" "delete review-keep-me"
check_absent   "housekeeping: nor is anything else unnamed"   "$out" "delete bootstrap"
check_contains "housekeeping: old transcripts are listed"     "$out" "old.jsonl"
check_contains "housekeeping: and never deleted"              "$out" "never deleted here"
check_equal    "housekeeping: a dry run deletes nothing" \
  "$([ -d "$HK/scratch/piece-901-gone" ] && echo kept || echo gone)" "kept"

out="$(hk)"
check_contains "housekeeping: the live run reports what it freed" "$out" "Freed"
check_equal    "housekeeping: the dead scratch directory is gone" \
  "$([ -d "$HK/scratch/piece-901-gone" ] && echo kept || echo gone)" "gone"
check_equal    "housekeeping: the live one is still there" \
  "$([ -d "$HK/scratch/piece-902-live" ] && echo kept || echo gone)" "kept"
check_equal    "housekeeping: the review directory is untouched" \
  "$([ -d "$HK/scratch/review-keep-me" ] && echo kept || echo gone)" "kept"
check_equal    "housekeeping: the git-worktree directory is untouched" \
  "$([ -d "$HK/scratch/piece-903-nested" ] && echo kept || echo gone)" "kept"
check_equal    "housekeeping: a file in the scratch root is untouched" \
  "$([ -f "$HK/scratch/conductor.hold" ] && echo kept || echo gone)" "kept"
check_equal    "housekeeping: the merged branch is gone" \
  "$(git -C "$HK/repo" show-ref --verify --quiet refs/heads/piece-900-merged && echo kept || echo gone)" "gone"
check_equal    "housekeeping: main is still there" \
  "$(git -C "$HK/repo" show-ref --verify --quiet refs/heads/main && echo kept || echo gone)" "kept"
check_equal    "housekeeping: the transcript is still there" \
  "$([ -f "$HK/transcripts/old.jsonl" ] && echo kept || echo gone)" "kept"
else
  printf 'skip  housekeeping: filesystem age checks require GNU find (Linux runtime target)\n'
  HK="$WORK/housekeeping"
  mkdir -p "$HK"
fi

# The release review, read from a file:// changelog so that nothing goes out.
cat > "$HK/CHANGELOG.md" <<'CHANGELOG'
# Changelog

## 1.0.3

- Added a thing about hooks
- Added a thing about nothing in particular

## 1.0.2

- Fixed something in the sandbox

## 1.0.1

- Added a thing about hooks that is already reviewed
CHANGELOG
printf '# one term per line\nhooks\n\nsandbox\n' > "$HK/watchlist"
printf '1.0.1\n' > "$HK/version"

if command -v curl >/dev/null 2>&1; then
  out="$(bash "$SCRIPTS/changelog-review.sh" --url "file://$HK/CHANGELOG.md" \
        --version-file "$HK/version" --watchlist "$HK/watchlist" 2>/dev/null)"
  check_contains "release review: a newer version is shown"      "$out" "## 1.0.3"
  check_contains "release review: and so is the one below it"    "$out" "## 1.0.2"
  check_absent   "release review: the reviewed version is not"   "$out" "## 1.0.1"
  check_contains "release review: an entry on the watch list"    "$out" "Added a thing about hooks"
  check_absent   "release review: one off it is filtered out"    "$out" "nothing in particular"
  check_contains "release review: it names the version to record" "$out" "1.0.3"

  printf '1.0.3\n' > "$HK/version"
  out="$(bash "$SCRIPTS/changelog-review.sh" --url "file://$HK/CHANGELOG.md" \
        --version-file "$HK/version" --watchlist "$HK/watchlist" 2>/dev/null)"
  check_equal    "release review: nothing newer prints nothing"  "$out" ""

  out="$(bash "$SCRIPTS/changelog-review.sh" --url "file://$HK/CHANGELOG.md" \
        --version-file "$HK/version" --watchlist "$HK/watchlist" --all 2>&1 >/dev/null)"
  check_contains "release review: and says so on standard error" "$out" "nothing newer than 1.0.3"

  out="$(bash "$SCRIPTS/changelog-review.sh" --url "file://$HK/CHANGELOG.md" \
        --version-file "$HK/nope" 2>&1 || true)"
  check_contains "release review: a missing version file is refused" "$out" "Cannot read the version file"
else
  printf 'skip  release review: curl is not installed\n'
fi

# --- 8. the plugin carries no project vocabulary ----------------------------

# The words themselves are not written here, or this file would be the one hit.
# Pass them in:  SQUAD_FORBIDDEN_WORDS='one|two|three' bash scripts/selftest.sh
if [ -n "${SQUAD_FORBIDDEN_WORDS:-}" ]; then
  hits="$(grep -rilE "$SQUAD_FORBIDDEN_WORDS" "$ROOT" --exclude-dir=.git --exclude-dir=results || true)"
  if [ -z "$hits" ]; then
    ok "generic: no project vocabulary appears in the plugin"
  else
    bad "generic: no project vocabulary appears in the plugin" "$hits"
  fi
else
  printf 'skip  generic: set SQUAD_FORBIDDEN_WORDS to check the plugin carries no project vocabulary\n'
fi

# --- 9. the two manifests agree on a version ---------------------------------

# An installed or archived plugin carries no marketplace file; only a checkout does.
marketplace_file="$ROOT/../../../.claude-plugin/marketplace.json"
if [ ! -r "$marketplace_file" ]; then
  printf 'skip  manifests: no marketplace file beside this copy (an installed or archived plugin)\n'
else
plugin_version="$(jq -r '.version // empty' "$ROOT/.claude-plugin/plugin.json" 2>/dev/null)"
marketplace_plugin_version="$(jq -r '.plugins[0].version // empty' "$ROOT/../../../.claude-plugin/marketplace.json" 2>/dev/null)"
marketplace_version="$(jq -r '.version // empty' "$ROOT/../../../.claude-plugin/marketplace.json" 2>/dev/null)"
if [ -z "$plugin_version" ] || [ -z "$marketplace_plugin_version" ]; then
  bad "manifests: both carry a version" "plugin.json='$plugin_version' marketplace.json plugin='$marketplace_plugin_version'"
else
  check_equal "manifests: plugin.json and marketplace.json's plugin entry agree" \
    "$marketplace_plugin_version" "$plugin_version"
fi
check_equal "manifests: marketplace.json's own version matches the plugin entry" \
  "$marketplace_version" "$marketplace_plugin_version"
fi

# --- the count --------------------------------------------------------------

printf '\n%s passed, %s failed\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
