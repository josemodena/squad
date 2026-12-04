#!/usr/bin/env bash
# Start a Project Manager session when the quota allows and none is alive,
# and wake one that is alive but idle while work is In progress.
#
# A systemd user timer runs this every ten minutes. It starts a session only
# when all of these are true:
#
#   1. no session is alive: the terminal multiplexer holds no tab of the Chief
#      of Staff's name (with pm_sessions: two, the work session's record names
#      no running process);
#   2. the quota command says "run";
#   3. the newest hand-over comment on the current sprint issue lists a next
#      action, which means anything other than the default "nothing recorded"
#      text the hand-over writes when it is given none;
#   4. no hold is in force;
#   5. the last session it started left a hand-over behind, or an hour has
#      passed since that start.
#
# When the tab is alive, wake.py decides instead: skip with the reason, or
# wake. A usage limit is handled by one wake that the session's own hooks
# schedule for just after the reset (a one-shot systemd timer that runs this
# script with --scheduled); the tick is the backstop for an idle session whose
# reset time could not be read or that stopped for any other reason. See
# wake.py for the conditions.
#
# It never starts a second session while one is alive and it never kills one.
# Every run writes exactly one line to the log saying what it decided and why,
# so a session that did not start or was not woken can always be explained.
#
# Nothing here knows a project. The multiplexer session, the tab name, the
# harness command, the quota command, the scratch root and the sprint issue all
# come from .claude/squad.local.md or from the other Squad scripts.
#
# Options:
#   --issue <n>         the sprint issue to read, instead of the current one
#   --dry-run           decide and log, but start or type nothing
#   --scheduled <id>    the one-shot wake after a usage-limit reset, for the
#                       harness session with that id
#
# Environment, for tests and for a hold:
#   SQUAD_PROJECT_DIR           the project whose settings to read; the timer
#                               sets it, because a service has no working
#                               directory of its own
#   SQUAD_CONDUCTOR_QUOTA       force the quota verdict
#   SQUAD_CONDUCTOR_HANDOVER    use this text as the newest hand-over
#   SQUAD_CONDUCTOR_COOLDOWN    seconds to wait after a start before another
#                               may be considered (default 120)
#   SQUAD_CONDUCTOR_BACKOFF     seconds to wait after a start that left no
#                               hand-over behind (default 3600)
#   SQUAD_CONDUCTOR_LOG         where to log (default <scratch root>/conductor.log)
set -uo pipefail

SQUAD_TOOL="conductor.sh"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/settings.sh
. "$SCRIPT_DIR/lib/settings.sh"

usage() {
  cat >&2 <<'USAGE'
Usage:
  conductor.sh [--issue <number>] [--dry-run]
  conductor.sh --scheduled <session-id> [--dry-run]

  --issue       the sprint issue to read; without it, the current sprint issue
  --dry-run     decide and log, but start or type nothing
  --scheduled   the one wake after a usage-limit reset (the timer runs it)
USAGE
  exit 1
}

issue_number=""
dry_run=0
scheduled=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --issue)   issue_number="${2:-}"; [ -n "$issue_number" ] || usage; shift 2 ;;
    --dry-run) dry_run=1; shift ;;
    --scheduled) scheduled="${2:-}"; [ -n "$scheduled" ] || usage; shift 2 ;;
    -h|--help) usage ;;
    *) squad_die "Unknown option '$1'." ;;
  esac
done

squad_load_settings

# Observe replies without spending model capacity or changing board state.
# Errors persist a bounded backoff; normal recovery must still process other work.
if [ "$SQUAD_CONTINUATION_MODE" = native ]; then
  bash "$SCRIPT_DIR/runtime.sh" inbox poll >/dev/null 2>&1 || true
fi

SESSION="$SQUAD_CONDUCTOR_SESSION"
TAB="$SQUAD_CONDUCTOR_TAB"
HARNESS="$SQUAD_CONDUCTOR_COMMAND"
STATE_DIR="$SQUAD_SCRATCH_ROOT"
LOG="${SQUAD_CONDUCTOR_LOG:-$STATE_DIR/conductor.log}"
LOCK="$STATE_DIR/conductor.lock"
STAMP="$STATE_DIR/conductor.started"
WAKE="$SCRIPT_DIR/wake.py"
ALIVE_SINCE="$STATE_DIR/conductor.alive_since"
COOLDOWN="${SQUAD_CONDUCTOR_COOLDOWN:-120}"
BACKOFF="${SQUAD_CONDUCTOR_BACKOFF:-3600}"

mkdir -p "$STATE_DIR"

log() {
  printf '%s  %-7s %s\n' "$(date -u '+%Y-%m-%d %H:%M:%S UTC')" "$1" "$2" >>"$LOG"
}

# A decision not to start is a normal outcome, not a failure: the timer would
# mark the service failed and stop being useful as a record.
skip() { log skip "$1"; exit 0; }

# wake.py prints one line, "<outcome><TAB><reason>". Log it as it is.
# An optional third argument goes in front of the reason, so the run still
# writes one line.
log_wake_line() {
  local line="$1" outcome reason
  outcome="${line%%$'\t'*}"
  reason="${line#*$'\t'}"
  [ -n "$outcome" ] && [ "$outcome" != "$line" ] || { log skip "${3:+$3; }$2"; return; }
  log "$outcome" "${3:+$3; }$reason"
}

# --- one run at a time ------------------------------------------------------

# The lock is held for the whole run. A second run that cannot take it says so
# and leaves; it never waits, because the timer will come round again.
if command -v flock >/dev/null 2>&1; then
  exec 9>"$LOCK"
  if [ -n "$scheduled" ]; then
    # A scheduled wake has one chance; it waits for a tick to finish.
    flock -w 120 9 || skip "lock held: the scheduled wake could not run beside another conductor run"
  else
    flock -n 9 || skip "lock held: another conductor run is in progress"
  fi
fi

# --- the scheduled wake -----------------------------------------------------

if [ -n "$scheduled" ]; then
  extra=()
  [ "$dry_run" -eq 0 ] || extra=(--dry-run)
  line="$(python3 "$WAKE" fire "$scheduled" "${extra[@]}" 2>/dev/null)"
  log_wake_line "$line" "scheduled wake: wake.py could not decide"
  exit 0
fi

# --- 0. the Project Manager's records ----------------------------------------

# The launcher records each role it opens. The session the work runs in comes
# from that record. With pm_sessions: two, a session is alive while the
# process its record names runs, never because a tab has its name: after a
# reboot the tabs come back with no process in them. Only the work session is
# woken; a lost management session is reopened, resumed, at no cost of a turn.
extra=()
[ "$dry_run" -eq 0 ] || extra=(--dry-run)
pm_line="$(SQUAD_SETTINGS="$SQUAD_SETTINGS_FILE" SQUAD_PROJECT_DIR="$(squad_project_dir)" \
  python3 "$SCRIPT_DIR/pm_cli.py" conductor-check "${extra[@]}" 2>/dev/null)"
[ -n "$pm_line" ] || skip "the Project Manager's records could not be read (pm_cli.py conductor-check failed)"
IFS=$'\x1f' read -r PM_MODE pm_state pm_session pm_tab pm_note <<<"$pm_line"
[ -z "$pm_session" ] || SESSION="$pm_session"

if [ "$PM_MODE" = two ]; then
  case "$pm_state" in
    skip) skip "$pm_note" ;;
    alive)
      TAB="$pm_tab"
      now="$(date -u +%s)"
      first_seen="$(cat "$ALIVE_SINCE" 2>/dev/null || true)"
      case "$first_seen" in
        (*[!0-9]*|'') first_seen="$now"; printf '%s\n' "$now" >"$ALIVE_SINCE" ;;
      esac
      age=$(( now - first_seen ))
      line="$(python3 "$WAKE" tick --session "$SESSION" --tab "$TAB" --alive-for "$age" "${extra[@]}" 2>/dev/null)"
      log_wake_line "$line" "work session alive in tab '$TAB' of session '$SESSION'; wake.py could not decide" "$pm_note"
      exit 0 ;;
    *) rm -f "$ALIVE_SINCE" 2>/dev/null || true ;;
  esac
fi

# --- 1. is a session already alive? ----------------------------------------

[ "$PM_MODE" = two ] || {
command -v zellij >/dev/null 2>&1 || squad_die "zellij is not on PATH, so no session can be started."

# The query's output and its exit status are read separately, because a
# multiplexer with no session at all exits non-zero and prints
# "No active zellij sessions found."; that is readable and empty, not
# unreadable. Any other non-zero exit means the multiplexer could not be
# asked, and fails closed exactly like tab_alive below: assume alive, never
# assume free.
session_exists() {
  local out status
  out="$(zellij list-sessions --short 2>&1)"
  status=$?
  if [ "$status" -eq 0 ]; then
    printf '%s\n' "$out" | grep -qxF "$SESSION"
    return
  fi
  case "$out" in
    *'No active zellij sessions found.'*) return 1 ;;
  esac
  skip "could not list the sessions of the multiplexer"
}

# A plain boolean, for the start block below. There, session_exists is asked
# again only to see whether a session it just tried to create has appeared;
# an unreadable multiplexer at that point is not "assume alive", it is
# "not yet", and the retry loop or the failure log after it handles that.
session_exists_quiet() {
  zellij list-sessions --short 2>/dev/null | grep -qxF "$SESSION"
}

# The query's output and its exit status are read separately, because a
# multiplexer that cannot be asked prints nothing and an empty answer reads
# exactly like "no tab of that name". An unreadable multiplexer means "assume
# alive", never "assume free": the one mistake that costs work is a second
# session started beside a live one.
tab_alive() {
  local names status
  names="$(zellij --session "$SESSION" action query-tab-names 2>/dev/null)"
  status=$?
  if [ "$status" -ne 0 ]; then
    skip "could not read the tabs of session '$SESSION'"
  fi
  printf '%s\n' "$names" | sed -e 's/\r$//' | grep -qxF "$TAB"
}

# The duration comes from a stamp of when this tab was first seen alive, not
# from counting runs, so it survives the timer being reconfigured. It is what
# lets a busy session read differently from a tab orphaned by a hard kill: a
# session-end that never ran leaves the name in place indefinitely, and the
# growing figure here is the tell.
if session_exists && tab_alive; then
  now="$(date -u +%s)"
  first_seen="$(cat "$ALIVE_SINCE" 2>/dev/null || true)"
  case "$first_seen" in
    (*[!0-9]*|'') first_seen="$now"; printf '%s\n' "$now" >"$ALIVE_SINCE" ;;
  esac
  age=$(( now - first_seen ))
  alive_line="session alive: a tab named '$TAB' is open in session '$SESSION', seen alive for ${age}s"
  extra=()
  [ "$dry_run" -eq 0 ] || extra=(--dry-run)
  line="$(python3 "$WAKE" tick --session "$SESSION" --tab "$TAB" --alive-for "$age" "${extra[@]}" 2>/dev/null)"
  log_wake_line "$line" "$alive_line; wake.py could not decide"
  exit 0
else
  rm -f "$ALIVE_SINCE" 2>/dev/null || true
fi
}

# --- 2. was one started a moment ago? --------------------------------------

# A tab takes a second or two to appear. Without this, two runs close together
# could both decide that nothing was alive.
# The stamp holds the time of the last start, in seconds since the epoch.
# Anything else in it counts as no start at all.
stamp_seconds() {
  local value
  value="$(cat "$STAMP" 2>/dev/null || true)"
  case "$value" in (*[!0-9]*|'') return 1 ;; esac
  printf '%s\n' "$value"
}

if started_at="$(stamp_seconds)" && [ "$COOLDOWN" -gt 0 ] 2>/dev/null; then
  age=$(( $(date -u +%s) - started_at ))
  if [ "$age" -lt "$COOLDOWN" ]; then
    skip "started ${age}s ago: waiting ${COOLDOWN}s before considering another"
  fi
fi

# --- 3. the hold ------------------------------------------------------------

# hold-status exits 0 for a hold in force and 1 for none. Anything else (it
# crashed, or python3 is missing) counts as a hold: an unreadable hold fails
# closed rather than letting a session start.
hold="$(python3 "$WAKE" hold-status 2>/dev/null)"
hold_rc=$?
if [ "$hold_rc" -eq 0 ]; then
  skip "hold: $hold"
elif [ "$hold_rc" -ne 1 ]; then
  skip "hold: the hold could not be read (hold-status exited $hold_rc), so it counts as in force"
fi

# --- 4. the quota -----------------------------------------------------------

# The quota command prints its verdict as the first word of its first line,
# taken from the tighter of its meters.
quota_verdict() {
  local bin out
  if [ -n "${SQUAD_CONDUCTOR_QUOTA:-}" ]; then printf '%s\n' "$SQUAD_CONDUCTOR_QUOTA"; return 0; fi
  bin="$(squad_quota_bin)"
  [ -n "$bin" ] || { printf 'unreadable\n'; return 0; }
  out="$("$bin" 2>&1)" || true
  printf '%s\n' "$out" | head -1 | awk '{print $1}' | tr -d ':'
}

verdict="$(quota_verdict)"
[ "$verdict" = "run" ] || skip "quota: $verdict"

if [ "$SQUAD_CONTINUATION_MODE" = native ]; then
  recovery="$(bash "$SCRIPT_DIR/runtime.sh" wake 2>/dev/null)" || skip "runtime recovery unreadable"
  [ "$(printf '%s' "$recovery" | jq -r '.ready')" = true ] || skip "no durable recovery work"
else
# --- 5. the sprint issue and its newest hand-over ---------------------------

if [ -z "$issue_number" ]; then
  issue_number="$(bash "$SCRIPT_DIR/squad.sh" sprint-issue 2>/dev/null)" || issue_number=""
  [ -n "$issue_number" ] || skip "no current sprint issue could be read from $SQUAD_REPOSITORY"
fi

if [ -n "${SQUAD_CONDUCTOR_HANDOVER:-}" ]; then
  handover="$SQUAD_CONDUCTOR_HANDOVER"
else
  handover="$(bash "$SCRIPT_DIR/handover.sh" --latest --issue "$issue_number" 2>/dev/null)" || handover=""
fi

[ -n "$handover" ] || skip "no hand-over comment on issue #$issue_number"

next_actions="$(printf '%s\n' "$handover" | squad_handover_section "$SQUAD_HANDOVER_NEXT_HEADING")"

[ -n "$next_actions" ] \
  || skip "no next action on issue #$issue_number: the hand-over's '$SQUAD_HANDOVER_NEXT_HEADING' section is empty"
[ "$next_actions" != "$SQUAD_HANDOVER_NEXT_DEFAULT" ] \
  || skip "no next action on issue #$issue_number: the hand-over records none"

# --- 6. did the last start leave a hand-over? -------------------------------

# A session that starts and then dies without writing a hand-over leaves the
# same next actions on the issue, so the next run would start another, and
# another, every ten minutes for nothing. When the stamp of the last start is
# newer than the hand-over being read, that start wrote no record: wait for a
# new hand-over, or for the hour to pass, before spending on another.
#
# A hand-over with no readable time is left alone. Unknown is not old.
if started_at="$(stamp_seconds)" && [ "$BACKOFF" -gt 0 ] 2>/dev/null; then
  handover_at="$(printf '%s\n' "$handover" | squad_handover_time)"
  if [ -n "$handover_at" ] && [ "$started_at" -gt "$handover_at" ]; then
    age=$(( $(date -u +%s) - started_at ))
    if [ "$age" -lt "$BACKOFF" ]; then
      skip "last start left no hand-over: backing off"
    fi
  fi
fi

fi # legacy handover compatibility

# --- 7. start ---------------------------------------------------------------

brief="Use the Squad project-manager skill. Read issue #${issue_number} for legacy narrative context. Read squad.sh recover, handle durable results and use native subagent notifications to keep work moving. Claim and checkpoint assignments. Preserve user pauses. Read the latest handover for narrative context."
project_dir="$(squad_project_dir)"

if [ "$dry_run" -eq 1 ]; then
  log dry-run "would open tab '$TAB' in session '$SESSION' running: $HARNESS \"$brief\""
  exit 0
fi

# With two sessions the launcher brings back or creates the zellij session
# itself, so that it knows the tabs it finds are the resurrected ones.
if [ "$PM_MODE" != two ] && ! session_exists; then
  # After a reboot there is no session to open a tab in. Creating a detached
  # one is safe: it never touches a session that is already there.
  zellij attach --create-background "$SESSION" >/dev/null 2>&1 || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    session_exists_quiet && break
    sleep 1
  done
  session_exists_quiet || { log failed "session '$SESSION' does not exist and could not be created"; exit 1; }
  created="session '$SESSION' created detached; "
fi

date -u +%s >"$STAMP"

# Use exactly the same project-scoped PM records as an interactive squad start.
# --background: the conductor never focuses a tab or attaches a client, and a
# client the new tab moves is put back on the tab it was on.
# The launcher prints indented JSON; the log keeps one line per run.
one_line() { printf '%s' "$1" | tr '\n' ' ' | tr -s ' '; }
if result="$(SQUAD_MEETING_ZELLIJ_SESSION="$SESSION" bash "$SCRIPT_DIR/start.sh" delivery --background 2>&1)"; then
  result="$(one_line "$result")"
  log started "${created:-}$result"
else
  log failed "${created:-}$(one_line "$result")"
  exit 1
fi
