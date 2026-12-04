#!/usr/bin/env bash
# Stop: close a turn of a Project Manager session that runs with board chat on
# (docs/board-chat.md).
#
# It acts only when SQUAD_BOARD_STATE names the session's board state and the
# mode there is on; every other session gets nothing. The turn's facts come
# from the turn file the prompt and display hooks wrote (scripts/lib/board.sh);
# the work log is read only for what that file cannot answer: the prompts'
# text, the shown messages' text, and activity over days.
#
# On every stop it appends a turn record to the work log, with the final
# message when the display hook did not log it. It then blocks at most once
# per turn, never when the harness is already continuing for a Stop hook, and
# only where hiding could lose something, because shown text cannot be taken
# back. The first case that applies wins:
#   1. a DECISION or ANSWER was hidden by a mechanical check;
#   2. the person typed and nothing was shown;
#   3. an agent's turn showed nothing and its hidden last message names an
#      exception cue;
#   4. a DONE or STATUS was hidden by a mechanical check;
#   5. the end-of-day STATUS is due, or the quiet limit has passed.
# A WARNING is never hidden by the checks; one that failed a check, and every
# other check on a shown message, becomes a note that the prompt hook hands
# over at the next turn. The PM corrects its own slips silently, so no reason
# or note asks it to account for one.
#
# Shell and jq only. On any failure it blocks nothing and the turn ends.
set -uo pipefail

# Read the hook's input first, on every path. Since Claude Code 2.1.299 an
# action the harness cannot hand to a hook is refused, not let through.
input=""
[ -t 0 ] || input="$(timeout 5 cat 2>/dev/null)" || true

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
# shellcheck source=../../scripts/lib/board.sh
. "$PLUGIN_ROOT/scripts/lib/board.sh" 2>/dev/null || exit 0
board_init "$input" || exit 0
command -v jq >/dev/null 2>&1 || exit 0

# --- what the model reads -----------------------------------------------------
# tools/check-repo.py: these texts may name only labels the rule defines, and use
# only its terms. %name% is filled in below.
R_DEMOTED='Your %label% message was hidden because its opening has %why%. Send it again under the board rules.'
R_UNANSWERED='The Decider wrote and saw no reply, because your text had no label. Reply now under ANSWER (or DECISION or WARNING). If this turn was not started by the Decider, end it with the single word ok.'
R_CUE="Your last note mentions '%cue%'. If the Decider must know it (questions 1 to 4), send it with its label; otherwise end with ok."
R_REWRITE='Your %label% message was hidden because its opening has %why%. Rewrite it as what users can now do, without internal references, or end with ok if nothing is left once the work verb is gone.'
R_STATUS_TODAY="The end-of-day STATUS is due. Read today's work log (%log%) and write it using the STATUS form."
R_STATUS_DAY="The end-of-day STATUS for %day% is due. Read that day's work log (%log%) and write it now using the STATUS form, dated %date%."
R_QUIET='Nothing has been shown to the Decider for %days% working days. Send a one-line STATUS using the STATUS form: is the goal on track for its date? End with what you need from them.'
N_HEADER='Notes on messages you showed, from the board rule. Apply them from your next labelled message, silently:'
N_FLAGGED='Your WARNING message was shown, but its opening has %why%; keep the first lines of the next one free of them.'
N_FIRST='The first sentence of your %label% message has %n% words; carry the point in 25 words or fewer.'
N_LONG='Your %label% message has %n% words; keep DONE and STATUS under 120 words, DECISION and WARNING under 180.'
N_REFS='Your %label% message names internal references (%refs%); leave out issue and pull request numbers, branches, hashes and paths.'
N_VERBS='Your %label% message describes activity (%verbs%); say what users can now do, or keep it in the log.'
N_ASK='Your %label% message has no ask; end it with a "Need from you" line or "If I hear nothing by <date>, I will".'
N_EFFORT='Your %label% message mentions effort (%words%) without a budget; set it against the budget or leave it out.'
N_DUPLICATE='Your %label% message repeats one already shown today; send something new or nothing.'
N_SECOND='Your %label% message is the second DONE or STATUS shown today; keep to one a working day.'
# --- end of what the model reads ----------------------------------------------

# Exception cues in a hidden note: wording addressed to the Decider, the word
# decider itself (not after a hyphen, so a label such as action-for-decider is
# routine), or one of the few forecast and exposure words that are never
# routine. Whole words, any case, so "approved", "security review passed" and
# "slipped past" are not cues. The leftmost match is the cue the reason names.
CUES="need (you|your [a-z-]+)|need from you|need a decision|your (decision|approval|sign-off|go-ahead|call|answer|input)"
CUES+="|(can|could|would|will|should|must|do) you|you (must|need|should|may want)|let you know|(should|shall) I"
CUES+="|waiting (on|for) (you|the decider)"
CUES+="|(tell|ask|warn|for) the decider|the decider (must|needs|should|has to|will want)|(?<!-)decider"
CUES+="|at risk|will miss|off track|over budget|(data|security) (breach|leak|incident)|exposed|leaked|overrun"

# Fixtures set the clock through SQUAD_BOARD_NOW (epoch); nothing sets it in a
# real session. Unset, EPOCHSECONDS loses its special meaning, so board_now
# and every record written below follow the fixture's time.
if [[ "${SQUAD_BOARD_NOW:-}" =~ ^[0-9]+$ ]]; then unset EPOCHSECONDS; EPOCHSECONDS="$SQUAD_BOARD_NOW"; fi
board_now
now="$BOARD_EPOCH" today="$BOARD_DAY"

parsed="$(printf '%s' "$input" | jq -j 'if type != "object" then error("not an object") else . end
  | ([(.prompt_id // "" | tostring), (.session_id // "" | tostring), (.stop_hook_active == true | tostring)]
     | map(gsub("[\u001f\n]"; " ")) | join("\u001f")), "\n", (.last_assistant_message // "" | tostring), "."' 2>/dev/null)" || exit 0
header="${parsed%%$'\n'*}"
last="${parsed#*$'\n'}"
last="${last%.}"
IFS=$'\x1f' read -r pid sid active <<<"$header"

# In an interactive session the harness can run this hook while the display
# hook is still handling the turn's last message, so the turn file does not
# yet say it was shown, and a shown ANSWER would read as no reply at all.
# Wait for the display hook to log the last message, a little: up to
# SQUAD_BOARD_STOP_WAIT tenths of a second (35 by default: longer than the
# display hook's own 3-second limit in hooks.json, so a slow display hook
# cannot leave a shown ANSWER unseen; this hook's limit there is 10 seconds).
# A message the display hook never logs (it failed open) costs that wait
# once a turn.
if [ -n "$last" ] && board_safe_id "$pid"; then
  want="logged=$(printf '%s' "$last" | board_text_sha 2>/dev/null)"
  tenths="${SQUAD_BOARD_STOP_WAIT:-35}"
  [[ "$tenths" =~ ^[0-9]{1,3}$ ]] || tenths=35
  while [ "$tenths" -gt 0 ] && ! grep -qxF -- "$want" "$BOARD_TURN_DIR/$pid" 2>/dev/null; do
    sleep 0.1
    tenths=$((tenths - 1))
  done
fi

# --- the turn file ------------------------------------------------------------
origin=typed blocked=0 hidden_final=""
shown=() demoted=() flagged=() logged=() ordered=()
if board_safe_id "$pid"; then
  origin="$(board_turn_origin "$pid")"
  board_turn_lines "$pid"
  for line in "${BOARD_TURN_LINES[@]}"; do
    case "$line" in
      visible=*) shown+=("${line#*=}") ordered+=("$line") ;;
      demoted=*) demoted+=("${line#*=}") ordered+=("$line") ;;
      flagged=*) flagged+=("${line#*=}") ;;
      hidden_final=*) hidden_final="${line#*=}" ;;
      logged=*) logged+=("${line#*=}") ;;
      # A WARNING flagged before a block was noted at that stop.
      blocked=*) blocked=1 flagged=() ;;
    esac
  done
else
  pid=""
fi
# The mark outlives the turn file, so a later stop of the same prompt with no
# prompt hook in between never blocks again; the prompt hook removes it.
[ -n "$pid" ] && board_safe_id "$pid" && [ -e "$BOARD_TURN_DIR/$pid.blocked" ] && blocked=1
no_block=0
{ [ "$active" = true ] || [ -z "$pid" ] || [ "$blocked" = 1 ]; } && no_block=1

# The turn record, the log's backstop for the final message: written on every
# path, once this turn's records have been read, so the next stop of the same
# turn notes only what was shown after this one.
turn_record() {
  local text="$last" sha s
  if [ -n "$last" ] && [ "${#logged[@]}" -gt 0 ]; then
    sha="$(printf '%s' "$last" | board_text_sha 2>/dev/null)"
    for s in "${logged[@]}"; do [ "$s" = "$sha" ] && { text=""; break; }; done
  fi
  printf '%s' "$text" | board_log turn "$origin" false "" "" "$sid" "$pid" 2>/dev/null
}
finish() { turn_record; board_turn_clear "$pid" 2>/dev/null; exit 0; }

# --- what the turn file cannot answer: the texts, from the log ----------------
# This turn's records, in log order (a turn can cross midnight).
turn_records() {
  [ -n "$pid" ] || return 0
  local f yesterday
  printf -v yesterday '%(%Y-%m-%d)T' "$((now - 86400))"
  for f in "$(board_log_file "$yesterday")" "$(board_log_file "$today")"; do
    [ -r "$f" ] && grep -F -- "\"$pid\"" "$f"
  done
  return 0
}
today_shown() { [ -r "$(board_log_file "$today")" ] && grep -E '"visible": ?true' "$(board_log_file "$today")"; return 0; }

result="$(jq -c "$BOARD_JQ"'
  def fill($m): reduce ($m | to_entries[]) as $e (.; gsub("%" + $e.key + "%"; $e.value | tostring));
  def trim: sub("^\\s+"; "") | sub("\\s+$"; "");
  def words: [scan("\\S+")] | length;
  def quoted: map("\"" + . + "\"") | join(", ");
  def text: (.text // "") | tostring;
  def body($l): sub("^\\s*(\\*\\*|#+ )?" + $l + "\\b([^:\\n]{0,40}:)?\\**\\s*"; "");
  def notes($today):
    . as $m | (.label // "") as $l | text as $t | ($t | body($l)) as $b
    | (($b | capture("^(?<s>[^\\n]*?[.!?])(\\s|$)").s) // ($b | split("\n")[0])) as $first
    | ($t | board_refs) as $refs
    | ($t | board_verbs) as $vs
    | [$t | scan("\\b(hours?|tokens?|agents?|passes)\\b"; "i") | .[0]] as $effort
    | ($t | words) as $n
    | [ (if ($first | words) > 25 then $n_first | fill({label: $l, n: ($first | words)}) else empty end),
        (if (($l == "DONE" or $l == "STATUS") and $n > 120) or (($l == "DECISION" or $l == "WARNING") and $n > 180)
         then $n_long | fill({label: $l, n: $n}) else empty end),
        # A WARNING flagged for a reference already gets the flag note.
        (if ($refs | length) > 0 and (($l == "WARNING" and $m.gate == "identifier") | not) then $n_refs | fill({label: $l, refs: ($refs | quoted)}) else empty end),
        (if ($vs | length) > 0 then $n_verbs | fill({label: $l, verbs: ($vs | quoted)}) else empty end),
        (if ($l == "DECISION" or $l == "WARNING") and ($t | test("need from you|if i hear nothing"; "i") | not)
         then $n_ask | fill({label: $l}) else empty end),
        (if ($effort | length) > 0 and ($t | test("budget"; "i") | not)
         then $n_effort | fill({label: $l, words: ($effort | map(ascii_downcase) | unique | quoted)}) else empty end),
        (if ([$today[] | select(text == $t)] | length) > 1 then $n_duplicate | fill({label: $l}) else empty end),
        (if ($l == "DONE" or $l == "STATUS") and ([$today[] | select((.label == "DONE" or .label == "STATUS")
              and (.ts < $m.ts or (.ts == $m.ts and . != $m)))] | length) > 0
         then $n_second | fill({label: $l}) else empty end) ];

  # Every typed prompt of the turn must match a scheduled prompt for the turn
  # not to be the Decider'"'"'s. No typed prompt text counts as typed: the safe side.
  [.session_crons[]? | .prompt? | strings
   | {clip: test("… \\[\\+[0-9]+ chars\\]$"), p: (sub("\\s*… \\[\\+[0-9]+ chars\\]$"; "") | trim)}
   | select(.p != "")] as $crons
  | [$turn[] | select(.kind == "prompt" and .origin != "auto") | text | trim] as $typed
  | ((if $typed == [] then [null] else $typed end)
     | map(. as $t | select($t == null or ([$crons[] | select(.p == $t or (.clip and ($t | startswith(.p))))] | length) == 0))
     | length > 0) as $unanswered
  # A labelled message hidden by a check is case 1 or 4, not a cue.
  | (if ($hidden | board_label) != "" then ""
     else ([$hidden | match("\\b(" + $cues + ")\\b"; "i").string] | first) // "" end) as $cue
  # Notes only for messages shown since this turn last stopped, so none repeats.
  | (([$turn[] | .kind] | indices("turn") | last) // -1) as $seen
  | {unanswered: $unanswered, cue: $cue,
     notes: [$turn[($seen + 1):][] | select(.kind == "message" and .visible == true and .gate != "harness") | notes($today)[]]}' \
  --arg hidden "${hidden_final:-${last:0:8000}}" --arg cues "$CUES" \
  --arg n_first "$N_FIRST" --arg n_long "$N_LONG" --arg n_refs "$N_REFS" --arg n_verbs "$N_VERBS" \
  --arg n_ask "$N_ASK" --arg n_effort "$N_EFFORT" --arg n_duplicate "$N_DUPLICATE" --arg n_second "$N_SECOND" \
  --slurpfile turn <(turn_records | jq -R -c --arg pid "$pid" 'fromjson? | select(type == "object" and .pid == $pid)') \
  --slurpfile today <(today_shown | jq -R -c 'fromjson? | select(type == "object" and .kind == "message" and .visible == true and .gate != "harness")') \
  <<<"$input" 2>/dev/null)" || finish
[ -n "$result" ] || finish
IFS=$'\x1f' read -r unanswered cue < <(jq -r '[(.unanswered | tostring), .cue] | join("\u001f")' <<<"$result" 2>/dev/null) || finish
turn_record
finish() { board_turn_clear "$pid" 2>/dev/null; exit 0; }

why() {
  case "$1" in
    identifier) printf 'an internal reference' ;;
    activity) printf 'a work verb straight after the label' ;;
    *) printf 'an internal reference or a work verb' ;;
  esac
}
fill_label() { local r="${1//%label%/$2}"; printf '%s' "${r//%why%/$(why "$3")}"; }
# A demotion counts until a message with the same label is shown after it in
# the turn; the turn file is append-only, so its order is the turn's order.
first_demoted() {  # labels...: the first such demotion not resent, as LABEL:gate
  local i j d resent
  for ((i = 0; i < ${#ordered[@]}; i++)); do
    [[ "${ordered[i]}" == demoted=* ]] || continue
    d="${ordered[i]#demoted=}"
    case " $* " in *" ${d%%:*} "*) ;; *) continue ;; esac
    resent=0
    for ((j = i + 1; j < ${#ordered[@]}; j++)); do
      [ "${ordered[j]}" = "visible=${d%%:*}" ] && { resent=1; break; }
    done
    [ "$resent" = 0 ] && { printf '%s' "$d"; return 0; }
  done
  return 1
}

# --- cases 1 to 4 -------------------------------------------------------------
reason="" case_name=""
if [ "$no_block" = 0 ]; then
  if d="$(first_demoted DECISION ANSWER)"; then
    reason="$(fill_label "$R_DEMOTED" "${d%%:*}" "${d#*:}")" case_name=demoted
  elif [ "$origin" != auto ] && [ "${#shown[@]}" = 0 ] && [ "$unanswered" = true ]; then
    reason="$R_UNANSWERED" case_name=unanswered
  elif [ "$origin" = auto ] && [ "${#shown[@]}" = 0 ] && [ -n "$cue" ]; then
    reason="${R_CUE//%cue%/$cue}" case_name=cue
  elif d="$(first_demoted DONE STATUS)"; then
    reason="$(fill_label "$R_REWRITE" "${d%%:*}" "${d#*:}")" case_name=rewrite
  fi
fi

# --- case 5: the end-of-day STATUS and the quiet limit, from the log over days --
log="$BOARD_LOG_DIR"
day() { printf '%(%Y-%m-%d)T' "$1"; }
working() { local u; printf -v u '%(%u)T' "$1"; [ "$u" -le 5 ]; }
files_from() {  # every day file from date $1 to $2 (default today), one per line
  local d="$1" end="${2:-$today}" i=0 t
  # Noon steps day by day across a change of clock; one date call in all.
  t="$(date -d "$d 12:00" +%s 2>/dev/null)" || return 0
  while [[ ! "$d" > "$end" ]] && [ "$i" -lt 40 ]; do
    [ -r "$log/$d.jsonl" ] && printf '%s\n' "$log/$d.jsonl"
    t=$((t + 86400)); printf -v d '%(%Y-%m-%d)T' "$t"; i=$((i + 1))
  done
}
# Whether any record since an epoch, in files, matches a jq condition: prints
# true or false. It reads only what the check needs: newest first, only the
# lines grep finds for PATTERN, and jq stops at the first match. Times compare
# as UTC strings, the form every record carries.
any_since() {  # since, pattern, condition, files...
  local since="$1" pattern="$2" cond="$3" files=() i
  shift 3
  [ "$#" -gt 0 ] || { echo false; return; }
  for ((i = $#; i > 0; i--)); do files+=("${!i}"); done
  TZ=UTC printf -v since '%(%Y-%m-%dT%H:%M:%SZ)T' "$since"
  tac "${files[@]}" 2>/dev/null | grep -E -- "$pattern" | jq -R -n -r --arg since "$since" --arg pid "$pid" \
    "[limit(1; inputs | fromjson? | select(type == \"object\" and (.ts | type) == \"string\" and .ts >= \$since and ($cond)))] | length > 0"
}
# Activity excludes this turn: a wake on an idle day does not make a STATUS due.
activity='(.kind == "prompt" or .kind == "message") and .pid != $pid'
activity_lines='"kind": ?"(prompt|message)"'
shown_status='.kind == "message" and .visible == true and .label == "STATUS"'
shown_status_lines='"label": ?"STATUS"'
# A harness message shows but is not the PM's: it does not end a quiet spell.
shown_any='.kind == "message" and .visible == true and .gate != "harness"'
shown_any_lines='"visible": ?true'
asked="" status_reason=""
IFS=$'\n'
if [ -z "$reason" ] && [ "$no_block" = 0 ] && working "$now"; then
  status_time="$(board_config status_time)"
  if [[ "$status_time" =~ ^([01]?[0-9]|2[0-3]):[0-5][0-9]$ ]]; then
    covered="$today"
    if [ "$now" -lt "$(date -d "$today $status_time" +%s)" ]; then
      # Before the time: the STATUS still owed is the previous working day's.
      covered="$(date -d "$today -1 day" +%Y-%m-%d)"
      while [ "$(date -d "$covered" +%u)" -gt 5 ]; do covered="$(date -d "$covered -1 day" +%Y-%m-%d)"; done
    fi
    # Today, any STATUS shown today settles it; a day being caught up needs
    # one shown since that day's time.
    since="$(date -d "$covered $status_time" +%s)"
    [ "$covered" = "$today" ] && since="$(date -d "$today" +%s)"
    if [ ! -e "$BOARD_STATUS_DIR/asked-$covered" ] \
       && [ "$(any_since 0 "$activity_lines" "$activity" $(files_from "$covered" "$covered"))" = true ] \
       && [ "$(any_since "$since" "$shown_status_lines" "$shown_status" $(files_from "$covered"))" = false ]; then
      asked="$covered"
      if [ "$covered" = "$today" ]; then
        status_reason="${R_STATUS_TODAY//%log%/$log/$today.jsonl}"
      else
        status_reason="${R_STATUS_DAY//%log%/$log/$covered.jsonl}"
        status_reason="${status_reason//%day%/$(date -d "$covered" '+%A %-d %B')}"
        status_reason="${status_reason//%date%/$covered}"
      fi
    fi
  fi
  quiet_days="$(board_config quiet_days)"
  if [ -z "$status_reason" ] && [[ "$quiet_days" =~ ^[1-9][0-9]?$ ]] && [ ! -e "$BOARD_STATUS_DIR/asked-$today" ]; then
    start="$now" n=0
    while [ "$n" -lt "$quiet_days" ]; do start=$((start - 86400)); working "$start" && n=$((n + 1)); done
    since_day="$(day "$start")"
    oldest="$(find "$log" -maxdepth 1 -name '????-??-??.jsonl' -printf '%f\n' 2>/dev/null | sort | head -1)"
    # Only once the log covers the whole period, so a new log is not quiet yet.
    if [ -n "$oldest" ] && [[ ! "${oldest%.jsonl}" > "$since_day" ]] \
       && [ "$(any_since "$start" "$shown_any_lines" "$shown_any" $(files_from "$since_day"))" = false ] \
       && [ "$(any_since "$start" "$activity_lines" "$activity" $(files_from "$since_day"))" = true ]; then
      asked="$today"
      status_reason="${R_QUIET//%days%/$quiet_days}"
    fi
  fi
  # Mark first: if the mark cannot be written, do not ask, so it is never asked twice.
  if [ -n "$status_reason" ] && mkdir -p "$BOARD_STATUS_DIR" 2>/dev/null \
     && : >"$BOARD_STATUS_DIR/asked-$asked" 2>/dev/null; then
    reason="$status_reason" case_name=status
  else
    asked=""
  fi
fi
unset IFS

# --- notes for the next turn ----------------------------------------------------
notes="$(jq -r '.notes[]' <<<"$result" 2>/dev/null)"
declare -A seen_flag=()
for f in "${flagged[@]}"; do
  [ -n "${seen_flag[$f]:-}" ] && continue
  seen_flag[$f]=1
  note="${N_FLAGGED//%why%/$(why "${f#*:}")}"
  notes="$note${notes:+$'\n'$notes}"
done
if [ -n "$notes" ]; then
  body="- ${notes//$'\n'/$'\n'- }"
  board_append "$BOARD_FEEDBACK" "$body" "$N_HEADER" 2>/dev/null
  printf '%s' "$notes" | board_log feedback "$origin" false "" "" "$sid" "$pid" 2>/dev/null
fi

# --- the block ----------------------------------------------------------------
if [ -n "$reason" ]; then
  # blocked=1 in the turn file is what makes it once per turn: no mark, no block.
  if board_turn_add "$pid" blocked 1 2>/dev/null && ( umask 077; : >"$BOARD_TURN_DIR/$pid.blocked" ) 2>/dev/null; then
    printf '%s' "$reason" | board_log block "$origin" false "" "$case_name" "$sid" "$pid" 2>/dev/null
    jq -n -c --arg r "$reason" '{decision: "block", reason: $r}'
    exit 0
  fi
  [ -n "$asked" ] && rm -f "$BOARD_STATUS_DIR/asked-$asked"
fi
# The turn is over: its record is no longer needed.
finish
