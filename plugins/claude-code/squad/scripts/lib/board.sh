# Shared by the board chat hooks (docs/board-chat.md): the state paths, the
# work log writer, the label and gate tests and the turn-origin test.
#
# Source it; it defines functions and variables and runs nothing. It is on the
# hot path of the display hook, so it uses bash built-ins, jq, flock and
# sha1sum only: no Python, no settings parsing, no date(1).
#
# State under SQUAD_BOARD_STATE (mode 0700):
#   mode                 on or off
#   config               KEY=VALUE lines written at session start
#   log/YYYY-MM-DD.jsonl the work log, one JSON record per line, local date
#   turn/<prompt_id>     KEY=VALUE lines, appended, never rewritten:
#                          origin=typed|auto       one per prompt of the turn
#                          visible=<LABEL>         one per shown message
#                          demoted=<LABEL>:<gate>  one per demoted message
#                          flagged=WARNING:<gate>  a WARNING that failed a check;
#                                                  it is shown, never demoted
#                          hidden_final=<text>     each hidden message, flattened
#                                                  to one line; the last one counts
#                          logged=<sha1>           each message the display logged
#                          blocked=1               written by the Stop hook
#   msg/<message_id>.v   show|hide|pending \x1f label \x1f gate, the verdict of
#                        the first non-blank batch (pending until one comes)
#   msg/<message_id>.txt the message's text so far
#   feedback             notes for the next turn, plain text
#   status/last-visible  epoch of the last shown message
#   status/asked-YYYY-MM-DD
#   turn/<prompt_id>.blocked  the Stop hook blocked this prompt once; it stays
#                        after the turn file goes, until a prompt hook runs
#                        for that id again

BOARD_LABELS='DECISION|WARNING|DONE|STATUS|ANSWER'
# How the harness's own messages start: sign-in, API, usage and credit errors.
# It writes them as assistant text, so the display hook would hide them; one
# that starts with any of these always shows. This is the one list.
BOARD_HARNESS="API Error|Not logged in|Invalid API key|OAuth token|Prompt is too long"
BOARD_HARNESS+="|Credit balance is too low|Request timed out|You've hit your|You've reached your"
BOARD_HARNESS+="|You're out of usage|Claude AI usage limit"
BOARD_TEXT_CAP=8000
BOARD_PROMPT_CAP=4000

# jq definitions, for a jq program that starts with "$BOARD_JQ".
#   board_label: the label that opens the text, or "" (upper case only, so
#     "Done. All green." is no label; an opening "**" or "# " is allowed).
#   board_gate($label): "identifier" or "activity" when the first three lines
#     carry an internal reference or the label is followed by a work verb;
#     otherwise "". An internal reference is an issue number of three or more
#     digits ("#1 priority" is an ordinal), "PR 12", a commit hash, a branch
#     with a separator ("fix/retry-export", not "fix/workaround") or a file
#     path. Links are allowed: a web address, with or without its scheme, is
#     not read as a path. The verb may follow a colon, dash, full stop or
#     comma, in any case.
#   board_refs: every internal reference in the whole text (the Stop hook's
#     notes), by the same definition; board_verbs: every work verb that opens
#     a sentence or a list item.
#   board_harness: the text, after leading space, starts with a harness
#     prefix (a typographic apostrophe counts as a plain one);
#     board_harness_partial: it is a proper start of one, so more text could
#     make it one.
BOARD_JQ='
def board_head: sub("^\\s+"; "") | split("\n")[0:3] | join("\n");
def board_label:
  (board_head | split("\n")[0]
   | capture("^(\\*\\*|#+ )?(?<l>'"$BOARD_LABELS"')\\b")?.l) // "";
def board_plain: gsub("https?://\\S+"; "")
  | gsub("(?<![\\w/.-])[\\w-]+(\\.[\\w-]+)*\\.[A-Za-z]{2,}/\\S*"; "");
def board_ref_re: "(?<![&\\w])#[0-9]{3,}\\b|\\bPR ?[0-9]+\\b|\\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\\b|\\b(feat|fix|chore)/[\\w.]*[-_0-9/]([\\w./-]*\\w)?|[\\w./-]*\\w/[\\w.-]*\\w\\.[A-Za-z]\\w{0,4}\\b";
def board_verb_re: "merged|ran|started|finished|reviewed|opened|retried|launched|dispatched|shipped|fixed|deployed|closed";
def board_gate($label):
  board_head as $h
  | if $h | board_plain | test(board_ref_re)
    then "identifier"
    elif $label != "" and ($h | test("^(\\*\\*|#+ )?" + $label + "\\b(\\s+[^\\n:]{0,40}:)?[\\s*:.,\u2013\u2014-]*(?i:" + board_verb_re + ")\\b"))
    then "activity"
    else "" end;
def board_refs: [board_plain | match(board_ref_re; "g").string] | unique;
def board_verbs: [scan("(?:^|[.!?]\\s+|\\n[-*\\s]*)((?i:" + board_verb_re + "))\\b") | .[0]] | unique;
def board_harness_text: sub("^\\s+"; "") | gsub("\u2019"; "\u0027");
def board_harness_list: "'"$BOARD_HARNESS"'" | split("|");
def board_harness: board_harness_text as $t | any(board_harness_list[]; . as $p | $t | startswith($p));
def board_harness_partial:
  board_harness_text as $t | $t != "" and any(board_harness_list[]; startswith($t) and . != $t);
'

# Where a session that was not launched by squad start is recorded as a board
# chat session: one file per harness session id, named after it, whose first
# line is the board state directory. board-session.sh writes it at session
# start for the session in the conductor's tab (docs/guides/board-chat.md);
# nothing else does. It is per user, outside any project, because the hot
# path cannot read the settings to find the scratch root.
board_sessions_dir() {
  printf '%s' "${SQUAD_BOARD_SESSIONS:-${XDG_STATE_HOME:-$HOME/.local/state}/squad/board-sessions}"
}

# board_input_sid INPUT: the session id of a hook's input, by a built-in
# match (no jq on the hot path), or nothing.
board_input_sid() {
  [[ "${1:-}" =~ \"session_id\"[[:space:]]*:[[:space:]]*\"([A-Za-z0-9][A-Za-z0-9_.-]{0,127})\" ]] \
    && printf '%s' "${BASH_REMATCH[1]}"
}

# board_session_state INPUT: the board state of this session: SQUAD_BOARD_STATE
# when squad start set it, else the state recorded for the input's session
# id. Fails when the session is not a board chat session.
board_session_state() {
  local sid file line=""
  if [ -n "${SQUAD_BOARD_STATE:-}" ]; then
    printf '%s' "$SQUAD_BOARD_STATE"
    return 0
  fi
  # A legacy meeting is never a board chat session.
  [ -z "${SQUAD_MEETING_ID:-}" ] || return 1
  sid="$(board_input_sid "${1:-}")" && [ -n "$sid" ] || return 1
  file="$(board_sessions_dir)/$sid"
  [ -r "$file" ] || return 1
  { IFS= read -r line; } 2>/dev/null <"$file"
  [[ "$line" == /* ]] && [ -d "$line" ] || return 1
  printf '%s' "$line"
}

# board_init [INPUT]: set the paths; succeed only when this session runs
# board chat and the mode is on. Anything else means: print nothing, write
# nothing. INPUT is the hook's input, for a session recorded by its id.
board_init() {
  BOARD_STATE="$(board_session_state "${1:-}")" || BOARD_STATE=""
  [ -n "$BOARD_STATE" ] || return 1
  BOARD_MODE_FILE="$BOARD_STATE/mode"
  BOARD_CONFIG="$BOARD_STATE/config"
  BOARD_LOG_DIR="$BOARD_STATE/log"
  BOARD_TURN_DIR="$BOARD_STATE/turn"
  BOARD_MSG_DIR="$BOARD_STATE/msg"
  BOARD_FEEDBACK="$BOARD_STATE/feedback"
  BOARD_STATUS_DIR="$BOARD_STATE/status"
  [ "$(board_mode)" = on ]
}

# board_mode: the mode file's first line, or nothing.
board_mode() {
  local line=""
  { IFS= read -r line; } 2>/dev/null <"${BOARD_STATE:-/nonexistent}/mode"
  printf '%s' "$line"
}

# board_config KEY: a value from the session's config, or nothing.
board_config() {
  local key value
  [ -r "$BOARD_STATE/config" ] || return 1
  while IFS='=' read -r key value; do
    [ "$key" = "$1" ] && { printf '%s' "$value"; return 0; }
  done <"$BOARD_STATE/config"
  return 1
}

# board_now: BOARD_TS (UTC, YYYY-MM-DDTHH:MM:SSZ, which fromdateiso8601
# reads), BOARD_DAY (local date, names the log file) and BOARD_EPOCH.
board_now() {
  BOARD_EPOCH="${EPOCHSECONDS:-$(printf '%(%s)T' -1)}"
  TZ=UTC printf -v BOARD_TS '%(%Y-%m-%dT%H:%M:%SZ)T' "$BOARD_EPOCH"
  printf -v BOARD_DAY '%(%Y-%m-%d)T' "$BOARD_EPOCH"
}

# board_log_file [DAY]: the work log file of a day, today by default.
board_log_file() {
  [ -n "${1:-}" ] || board_now
  printf '%s/%s.jsonl' "$BOARD_STATE/log" "${1:-$BOARD_DAY}"
}

# board_safe_id ID: a prompt or message id that is safe as a file name.
board_safe_id() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$ ]]
}

# board_append FILE TEXT [HEADER]: append TEXT and a newline in one write,
# under an exclusive flock on the file itself, so two writers never
# interleave. With HEADER, the line HEADER goes first unless the file already
# has it; the check is under the same lock, so parallel writers add it once.
# A file renamed away while waiting for the lock (the prompt hook takes the
# notes that way) is reopened once. New directories are mode 0700 and new
# files 0600.
board_append() {
  local file="$1" body="$2" fd status=1 try
  for try in 1 2; do
    if [ ! -e "$file" ]; then
      ( umask 077; mkdir -p "${file%/*}" && : >>"$file" ) || return 1
    fi
    exec {fd}>>"$file" || return 1
    if flock -w 2 "$fd"; then
      if [ "$try" = 1 ] && ! [ "/dev/fd/$fd" -ef "$file" ]; then
        exec {fd}>&-
        continue
      fi
      if [ -n "${3:-}" ] && ! grep -qxF -- "$3" "$file" 2>/dev/null; then
        body="$3"$'\n'"$body"
      fi
      printf '%s\n' "$body" >&"$fd" && status=0
    fi
    exec {fd}>&-
    break
  done
  return "$status"
}

# board_prune DAYS [--dry-run|--verbose|""] [keep]: remove the day logs and
# the status marks older than DAYS days (a whole number from 1; anything else
# prunes no log), and the turn/ and msg/ files not written for a day, which
# interrupted turns and messages leave; "keep" leaves those (a compaction can
# fall inside a long turn). Today's files always stay. Each listing is
# bounded by timeout; an entry that cannot go is left. Silent unless asked to
# say what goes. Not for the display hook's hot path.
board_prune() {
  local days="$1" how="${2:-}" cutoff="" name dir
  [ -n "${BOARD_STATE:-}" ] && [ -d "$BOARD_STATE" ] || return 0
  if [[ "$days" =~ ^[1-9][0-9]{0,3}$ ]]; then
    board_now
    printf -v cutoff '%(%Y-%m-%d)T' "$((BOARD_EPOCH - days * 86400))"
    while IFS= read -r name; do
      [[ "$name" =~ ^(log/|status/asked-)([0-9]{4}-[0-9]{2}-[0-9]{2})(\.jsonl)?$ ]] || continue
      [[ "${BASH_REMATCH[2]}" < "$cutoff" ]] && [ "${BASH_REMATCH[2]}" != "$BOARD_DAY" ] \
        && board_prune_one "$name" "$how"
    done < <(cd "$BOARD_STATE" 2>/dev/null && timeout 5 find log status -maxdepth 1 -type f \
               \( -name '????-??-??.jsonl' -o -name 'asked-????-??-??' \) 2>/dev/null)
  fi
  [ "${3:-}" = keep ] && return 0
  for dir in turn msg; do
    while IFS= read -r name; do
      board_prune_one "$name" "$how"
    done < <(cd "$BOARD_STATE" 2>/dev/null && [ -d "$dir" ] \
               && timeout 5 find "$dir" -maxdepth 1 -type f -mmin +1440 2>/dev/null)
  done
  return 0
}

board_prune_one() {  # NAME (relative to the state) and how
  if [ "$2" = --dry-run ]; then
    printf '  would delete %s\n' "$1"
  elif rm -f -- "$BOARD_STATE/$1" 2>/dev/null && [ "$2" = --verbose ]; then
    printf '  deleted %s\n' "$1"
  fi
  return 0
}

# board_log KIND ORIGIN VISIBLE LABEL GATE SID PID [CAP] < TEXT
# Append one work log record (schema version 1); the text is read from
# standard input and cut to CAP characters (default 8,000).
board_log() {
  local record
  board_now
  record="$(jq -Rsc --arg ts "$BOARD_TS" --arg kind "$1" --arg origin "$2" \
    --argjson visible "$3" --arg label "$4" --arg gate "$5" --arg sid "$6" --arg pid "$7" \
    --argjson cap "${8:-$BOARD_TEXT_CAP}" \
    '{v: 1, ts: $ts, sid: $sid, pid: $pid, kind: $kind, origin: $origin, visible: $visible,
      label: $label, gate: $gate, text: .[0:$cap]}')" || return 1
  board_append "$(board_log_file "$BOARD_DAY")" "$record"
}

# board_turn_add PID KEY VALUE [KEY VALUE ...]: add lines to the turn record
# in one locked write. Values are flattened to one line.
board_turn_add() {
  board_safe_id "$1" || return 1
  local file="$BOARD_STATE/turn/$1" lines="" value
  shift
  while [ "$#" -ge 2 ]; do
    value="${2//[$'\n\r\t']/ }"
    lines+="${lines:+$'\n'}$1=$value"
    shift 2
  done
  board_append "$file" "$lines"
}

# board_turn_lines PID: read the turn record into BOARD_TURN_LINES (empty
# when there is none). Built-ins only.
board_turn_lines() {
  BOARD_TURN_LINES=()
  board_safe_id "$1" || return 1
  [ -r "$BOARD_STATE/turn/$1" ] || return 0
  mapfile -t BOARD_TURN_LINES <"$BOARD_STATE/turn/$1"
}

# board_turn_get PID KEY: the last value of KEY in the turn record; fails
# when there is none.
board_turn_get() {
  local line found=1 value=""
  board_turn_lines "$1" || return 1
  for line in "${BOARD_TURN_LINES[@]}"; do
    [ "${line%%=*}" = "$2" ] && { value="${line#*=}"; found=0; }
  done
  printf '%s' "$value"
  return "$found"
}

# board_turn_count PID KEY: how many lines of KEY the turn record has.
board_turn_count() {
  local line n=0
  board_turn_lines "$1"
  for line in "${BOARD_TURN_LINES[@]}"; do
    [ "${line%%=*}" = "$2" ] && n=$((n + 1))
  done
  printf '%s' "$n"
}

# board_turn_origin PID: typed, auto or mixed. A turn with no recorded prompt
# counts as typed: the safe side costs one short continuation, never a lost
# reply.
board_turn_origin() {
  local line typed=0 auto=0
  board_turn_lines "$1"
  for line in "${BOARD_TURN_LINES[@]}"; do
    case "$line" in
      origin=auto) auto=1 ;;
      origin=*) typed=1 ;;
    esac
  done
  if [ "$auto" = 1 ] && [ "$typed" = 1 ]; then printf 'mixed'
  elif [ "$auto" = 1 ]; then printf 'auto'
  else printf 'typed'; fi
}

# board_turn_clear PID: remove the turn record (the Stop hook, at turn end).
board_turn_clear() {
  board_safe_id "$1" && rm -f "$BOARD_STATE/turn/$1"
}

# board_origin PROMPT: auto when the prompt, after leading blanks, starts with
# a background task's notification tag, with [wake], or with the conductor's
# fixed wake sentence; otherwise typed. Unknown shapes count as typed.
board_origin() {
  local text="$1" marker
  text="${text#"${text%%[![:space:]]*}"}"
  case "$text" in
    '<task-notification>'*|'[wake]'*) printf 'auto'; return 0 ;;
  esac
  marker="$(board_config wake_marker)"
  if [ -n "$marker" ] && [ "${text:0:${#marker}}" = "$marker" ]; then
    printf 'auto'
  else
    printf 'typed'
  fi
}

# board_text_sha < TEXT: SHA-1 of a message with trailing newlines removed,
# so the display hook's copy and the Stop hook's last message agree.
board_text_sha() {
  local text="" sum
  IFS= read -r -d '' text || true
  text="${text%"${text##*[!$'\n']}"}"
  read -r sum _ < <(printf '%s' "$text" | sha1sum)
  printf '%s' "$sum"
}
