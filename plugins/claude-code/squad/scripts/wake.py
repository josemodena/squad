#!/usr/bin/env python3
"""Wake an idle Project Manager session that has work in progress.

The conductor starts a session when none is alive. A tab that exists counts as
alive, even when the session in it has sat at an empty prompt for hours after
a usage limit stopped it. This file adds the wake, without any model having to
remember to schedule it.

  hook      The harness's hooks call it at every turn boundary. It keeps one
            small JSON record per harness session under
            <scratch_root>/conductor-sessions/: when the last turn started and
            ended, how it ended, whether a dialog waits, which zellij session
            and pane the harness runs in, and its process. When a turn, or an
            agent it started, ends on a usage limit, it reads the reset time
            and schedules ONE one-shot systemd user timer that wakes the
            session a little after the reset. No wake is sent before it.
  fire      The one-shot timer runs it (through conductor.sh --scheduled). It
            types the fixed resume message into the pane, by pane id, so the
            focus and the current tab never change; if the session is busy or
            a dialog is open it defers a few times instead.
  tick      The ten-minute conductor tick calls it when the tab is alive. It is
            the backstop: it wakes only when no one-shot is pending, no known
            reset is still ahead, the session has been idle long enough and
            work is In progress, with a backoff and a cap.
  hold      Writes, reads and releases the hold file. While a hold is in force
            nothing is started, scheduled, fired or woken.

The resume message is fixed: the plugin's text below, or one line from the
project's settings file. Nothing from the board, an issue, a pull request, a
transcript or any other data an outsider could write is ever typed. The board
is read only to count the items whose Status is In progress, and of the
transcript only the harness's own limit records are read, for a reset time.

Every decision is one line in the conductor's log.

Environment, for tests:
  SQUAD_CONDUCTOR_NOW            the time, in seconds since the epoch
  SQUAD_CONDUCTOR_BOARD_JSON     a file holding the board, instead of reading it
  SQUAD_ZELLIJ                   the zellij command (default: zellij)
  SQUAD_SYSTEMD_RUN, SQUAD_SYSTEMCTL  the systemd commands
  SQUAD_CONDUCTOR_TYPE_PAUSE     seconds between the paste and Enter (0.5)
  SQUAD_CONDUCTOR_VERIFY_PAUSE   seconds before checking the text went in (2)
  SQUAD_CONDUCTOR_STALE_TURN     seconds of silence after which a running turn
                                 is presumed interrupted (5400)
  SQUAD_CONDUCTOR_PENDING_GRACE  seconds background tasks are waited for, over
                                 conductor_background_grace_minutes (45)
  SQUAD_USAGE_FILE               the status-line usage reading
  SQUAD_HARNESS_COMM             the harness's process name (claude)
  SQUAD_CONDUCTOR_ALERT_TIMEOUT  seconds the alert command may take; it can
                                 only lower the 30-second limit
"""
import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

# --- the fixed text -----------------------------------------------------------

# Every wake starts with this marker. The hook recognises a prompt carrying it
# as the conductor's own, so a wake never counts as somebody answering.
MARKER = 'Squad conductor, automatic wake-up.'

DEFAULT_MESSAGE = (
    'This is not a message from the owner: the session has been idle while '
    'work is In progress. Read the board with squad.sh board. Find every piece '
    'In progress or In review that has no agent running, and its worktree. Take '
    'each one over with a fresh agent, following this project\'s rules. If you '
    'must wait for the owner, set a hold with squad.sh hold "reason" and stop. '
    'This message implies no approval or decision by the owner.'
)

# A wake is typed into a live terminal. Should the pane ever hold a shell
# rather than the harness, a character such as ; | & $ ` < > would mean
# something to it, so the text is limited to plain prose punctuation.
SAFE_TEXT = re.compile(r"[A-Za-z0-9 .,:'\"()?!/_-]+")
# The whole typed text (the marker and the message) is capped. The harness
# shows a long paste as a placeholder instead of its text; the screen check
# then never sees the text in the box, so such a message could never be
# submitted and would be left in the box on every wake. The threshold is the
# harness's and not documented; it is commonly given as 800 characters, which
# has not been checked against every release. 600 keeps a quarter of that in
# hand and still leaves 140 characters over the default text (460).
MAX_MESSAGE = 600

DEFAULT_AFTER_MINUTES = (15, 30, 60, 120)
WAKE_STATUSES = ('In progress',)
DEFER_SECONDS = 600
MAX_DEFERS = 6

# --- settings -----------------------------------------------------------------


def find_settings():
    explicit = os.environ.get('SQUAD_SETTINGS')
    if explicit:
        return Path(explicit) if Path(explicit).is_file() else None
    for base in (os.environ.get('SQUAD_PROJECT_DIR'), os.environ.get('CLAUDE_PROJECT_DIR')):
        if base and (Path(base) / '.claude/squad.local.md').is_file():
            return Path(base) / '.claude/squad.local.md'
    here = Path.cwd()
    for directory in (here, *here.parents):
        candidate = directory / '.claude/squad.local.md'
        if candidate.is_file():
            return candidate
    return None


def load_settings():
    """The front matter's top-level scalars, then SQUAD_* from the environment."""
    path = find_settings()
    values = {}
    if path:
        lines = path.read_text().splitlines()
        if lines and lines[0] == '---':
            for line in lines[1:]:
                if line == '---':
                    break
                if line and not line[0].isspace() and ':' in line:
                    key, value = line.split(':', 1)
                    values[key.strip()] = value.strip().strip('"\'')
    for key, value in os.environ.items():
        if key.startswith('SQUAD_'):
            values[key[6:].lower()] = value
    values['_file'] = str(path) if path else ''
    return values


def slug(text):
    text = re.sub(r'[^a-z0-9-]', '-', text.lower())
    return re.sub(r'-{2,}', '-', text).strip('-')


def conductor_session(config):
    return config.get('conductor_session') or 'claude'


def conductor_tab(config):
    return config.get('conductor_tab') or slug(config.get('chief_of_staff') or 'lead')


def scratch_root(config):
    return Path(os.path.expanduser(config.get('scratch_root') or '~/.cache/squad-scratch'))


SESSIONS_DIR = 'conductor-sessions'


def sessions_dir(config):
    return scratch_root(config) / SESSIONS_DIR


def hold_path(config):
    return scratch_root(config) / 'conductor.hold'


def wakes_path(config):
    return scratch_root(config) / 'conductor.wakes'


def log_path(config):
    return Path(config.get('conductor_log') or scratch_root(config) / 'conductor.log')


def now():
    forced = os.environ.get('SQUAD_CONDUCTOR_NOW')
    return float(forced) if forced else time.time()


def env_seconds(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def setting_int(config, key, default):
    try:
        return int(str(config.get(key, default)).strip())
    except ValueError:
        return default


def wake_enabled(config):
    return str(config.get('conductor_wake', 'on')).strip().lower() not in ('off', 'false', 'no', '0')


def after_minutes(config):
    raw = str(config.get('conductor_wake_after_minutes', '')).strip()
    if not raw:
        return DEFAULT_AFTER_MINUTES
    try:
        steps = tuple(int(part) for part in re.split(r'[,\s]+', raw.strip('[]')) if part)
    except ValueError:
        return None
    return steps if steps and all(step > 0 for step in steps) else None


def wake_message(config):
    """The text to type, or (None, why) when the setting is unusable.

    The project's line is checked before anything is stripped from it: it is
    one line of plain prose, with no control character or escape sequence, no
    newline, and no "!" or "/" where a line starts (the harness reads "!" there
    as a shell command and "/" as a slash command), and the whole text stays
    under the length cap.
    """
    raw = str(config.get('conductor_wake_message', ''))
    if any(ord(char) < 32 or 127 <= ord(char) < 160 for char in raw if char not in ' \t'):
        if '\n' in raw or '\r' in raw:
            return None, 'the wake message in the settings holds a line break; it must be one line'
        return None, 'the wake message in the settings holds a control character or an escape sequence'
    custom = raw.strip()
    if re.match(r'[!/]', custom):
        return None, 'the wake message in the settings starts with "!" or "/", which the harness reads as a command'
    text = MARKER + ' ' + (custom or DEFAULT_MESSAGE)
    if len(text) > MAX_MESSAGE:
        # Too long to be pasted as text (see MAX_MESSAGE): the default is
        # typed instead, and message_note() puts the reason on the log line.
        return MARKER + ' ' + DEFAULT_MESSAGE, ''
    if re.search(r'(?:^|[\r\n])\s*[!/]', text):
        return None, 'the wake message has "!" or "/" at the start of a line'
    if not SAFE_TEXT.fullmatch(text):
        return None, ('the wake message in the settings holds a character outside plain prose '
                      '(letters, digits, spaces and . , : \' " ( ) ? ! / _ -)')
    return text, ''


def message_note(config):
    """'' or, when the settings' message is over the cap, why the default is used."""
    raw = str(config.get('conductor_wake_message', ''))
    length = len(MARKER + ' ' + raw.strip())
    if raw.strip() and length > MAX_MESSAGE:
        return ('the wake message in the settings is refused: with the fixed first sentence it is %d characters, '
                'over the cap of %d (a longer paste is shown as a placeholder and could never be submitted), '
                'so the default message is used' % (length, MAX_MESSAGE))
    return ''


def stamp(seconds):
    if not seconds:
        return 'never'
    return dt.datetime.fromtimestamp(float(seconds), dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')


def duration(seconds):
    seconds = int(max(0, seconds))
    if seconds < 120:
        return '%ds' % seconds
    if seconds < 7200:
        return '%dm' % (seconds // 60)
    return '%dh%02dm' % (seconds // 3600, (seconds % 3600) // 60)


def private_dir(path, own=False):
    """Make a folder owner-only (0700) when this file creates it.

    `own` marks a folder that belongs to the wake alone (the session records):
    it is made owner-only even when it already exists with wider permissions.
    A folder it shares with the rest of Squad, such as the scratch root, is
    created owner-only but otherwise left as the owner set it.
    """
    path = Path(path)
    if not path.is_dir():
        missing = []
        for folder in (path, *path.parents):
            if folder.is_dir():
                break
            missing.append(folder)
        for folder in reversed(missing):
            try:
                folder.mkdir(mode=0o700)
            except FileExistsError:
                continue
            folder.chmod(0o700)
    elif own and (path.stat().st_mode & 0o077):
        path.chmod(0o700)
    return path


def private_open(path, flags):
    """Open a file owner-only (0600), and narrow it if it already exists wider."""
    descriptor = os.open(str(path), flags | os.O_CREAT, 0o600)
    try:
        if os.fstat(descriptor).st_mode & 0o077:
            os.fchmod(descriptor, 0o600)
    except OSError:
        os.close(descriptor)
        raise
    return descriptor


def log(config, outcome, reason):
    """One line in the conductor's log, in its format."""
    try:
        path = log_path(config)
        private_dir(path.parent)
        line = '%s  %-7s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime()), outcome,
                                  reason.replace('\n', ' '))
        with os.fdopen(private_open(path, os.O_WRONLY | os.O_APPEND), 'a') as handle:
            handle.write(line)
    except OSError:
        pass


# --- small JSON files under a lock --------------------------------------------


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def write_json(path, data):
    """Write a state file owner-only (0600), atomically."""
    path = Path(path)
    private_dir(path.parent, own=path.parent.name == SESSIONS_DIR)
    tmp = path.with_name('.' + path.name + '.%d.tmp' % os.getpid())
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    with os.fdopen(private_open(tmp, os.O_WRONLY | os.O_TRUNC | os.O_EXCL), 'w') as handle:
        handle.write(json.dumps(data, indent=1, sort_keys=True) + '\n')
    os.replace(tmp, path)


class Locked:
    def __init__(self, path):
        self.path = Path(str(path) + '.lock')

    def __enter__(self):
        private_dir(self.path.parent, own=self.path.parent.name == SESSIONS_DIR)
        self.handle = os.fdopen(private_open(self.path, os.O_WRONLY | os.O_APPEND), 'a')
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.handle, fcntl.LOCK_UN)
        self.handle.close()


# --- the reset time of a usage limit --------------------------------------------

WEEKDAYS = {name: index for index, names in enumerate(
    (('mon', 'monday'), ('tue', 'tues', 'tuesday'), ('wed', 'wednesday'), ('thu', 'thur', 'thurs', 'thursday'),
     ('fri', 'friday'), ('sat', 'saturday'), ('sun', 'sunday'))) for name in names}
MONTHS = {name: index + 1 for index, name in enumerate(
    ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'))}

NOTICE = re.compile(r"hit your\s+(?P<kind>[A-Za-z0-9 -]{1,30}?)\s+limit\b(?P<rest>[^\n]{0,160})", re.I)
RESETS = re.compile(r"resets\s+(?:at\s+|on\s+)?(?P<when>[^·•|\n]+?)\s*(?:\((?P<tz>[A-Za-z0-9_+/:-]{1,40})\))?\s*(?:[·•|]|\(error|$)", re.I)
CLOCK = re.compile(r"^(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm|a\.m\.|p\.m\.)?$", re.I)


def limit_kind(text):
    kind = text.strip().lower()
    if kind in ('5-hour', 'five-hour', '5 hour', 'session'):
        return 'five_hour'
    if kind in ('weekly', '7-day', 'seven-day'):
        return 'seven_day'
    return slug(kind) or 'unknown'


def zone(name):
    if not name:
        return dt.datetime.now().astimezone().tzinfo
    if name.upper() in ('UTC', 'GMT', 'Z'):
        return dt.timezone.utc
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001 -- an unknown zone is unparseable text
            return None
    return None


def parse_notice(text, reference):
    """Read a limit notice such as "You've hit your 5-hour limit · resets 5am (UTC)".

    Returns {'kind', 'reset_at'} or None when the text holds no notice or its
    time cannot be read. The time is read in the zone the notice names, or in
    the machine's local zone when it names none; a clock time at or before
    the reference means the next day, a weekday the next such day.
    """
    notice = NOTICE.search(text or '')
    if not notice:
        return None
    kind = limit_kind(notice.group('kind'))
    resets = RESETS.search(notice.group('rest'))
    if not resets:
        return {'kind': kind, 'reset_at': None}
    tz = zone(resets.group('tz'))
    if tz is None:
        return {'kind': kind, 'reset_at': None}
    words = resets.group('when').replace(',', ' ').replace(' at ', ' ').split()
    weekday = month = day = None
    clock = []
    for word in words:
        lower = word.lower().rstrip('.')
        if lower in WEEKDAYS:
            weekday = WEEKDAYS[lower]
        elif lower[:3] in MONTHS and lower.isalpha():
            month = MONTHS[lower[:3]]
        elif lower.isdigit() and month is not None and day is None and not clock:
            day = int(lower)
        elif re.fullmatch(r'\d{1,2}', lower) and month is None and day is None and not clock and \
                any(w.lower()[:3] in MONTHS for w in words):
            day = int(lower)
        else:
            clock.append(word)
    match = CLOCK.match(' '.join(clock).strip())
    if not match:
        return {'kind': kind, 'reset_at': None}
    hour, minute = int(match.group('h')), int(match.group('m') or 0)
    ampm = (match.group('ap') or '').lower().replace('.', '')
    if ampm:
        if not 1 <= hour <= 12:
            return {'kind': kind, 'reset_at': None}
        hour = hour % 12 + (12 if ampm == 'pm' else 0)
    if hour > 23 or minute > 59:
        return {'kind': kind, 'reset_at': None}
    base = dt.datetime.fromtimestamp(reference, tz)
    if month is not None and day is not None:
        try:
            candidate = base.replace(month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
        except ValueError:
            return {'kind': kind, 'reset_at': None}
        if candidate < base - dt.timedelta(days=1):
            candidate = candidate.replace(year=candidate.year + 1)
    else:
        candidate = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if weekday is not None:
            candidate += dt.timedelta(days=(weekday - candidate.weekday()) % 7)
            if candidate <= base:
                candidate += dt.timedelta(days=7)
        elif candidate <= base:
            candidate += dt.timedelta(days=1)
    return {'kind': kind, 'reset_at': candidate.timestamp()}


def transcript_tail(path, limit=512 * 1024):
    try:
        with open(os.path.expanduser(path), 'rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - limit))
            data = handle.read()
    except (OSError, TypeError):
        return []
    lines = data.split(b'\n')
    if size > limit:
        lines = lines[1:]
    records = []
    for line in lines:
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


def record_time(entry):
    value = entry.get('timestamp')
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


# A reset time is accepted only within this window around now: a time more
# than a few minutes past, or more than eight days ahead (the longest window
# is seven days), is not a reset the harness reported.
RESET_PAST = 300
RESET_AHEAD = 8 * 86400


def reset_in_range(reset, at):
    return isinstance(reset, (int, float)) and not isinstance(reset, bool) and \
        at - RESET_PAST <= float(reset) <= at + RESET_AHEAD


def reset_ahead(limit, at):
    """A recorded reset that is still ahead and inside the window, or None.

    A recorded time outside the window (a record written by an older version,
    or edited by hand) never counts, so it cannot silence the backstop.
    """
    reset = (limit or {}).get('reset_at')
    return float(reset) if reset_in_range(reset, at) and float(reset) > at else None


# The notice as the harness renders it, anchored at the start of the text:
# "You've hit your 5-hour limit · resets 5am (UTC)", optionally after
# "API Error: ". Text that merely contains the words somewhere is not read.
ANCHORED_NOTICE = re.compile(r"(?:API Error: )?(?P<notice>You've hit your [A-Za-z0-9 -]{1,30}? limit"
                             r"\s*[·•|]\s*resets\s[^\n<]{1,160})")

# The harness's own notification of a failed agent, read from its start: the
# task-id, tool-use-id and output-file elements, the failed status, then a
# summary that opens with the agent's quoted description. The description is
# written by the model that started the agent and the harness does not escape
# it, so it is never read: see failed_agent_notice.
FAILED_AGENT = re.compile(
    r'<task-notification>\s*(?:<(?P<tag>task-id|tool-use-id|output-file)>[^<\n]*</(?P=tag)>\s*)*'
    r'<status>failed</status>\s*<summary>Agent "[^"\n<]{0,200}" failed: ')
# The harness's reason, which is everything after the single '" failed: ' up
# to the closing summary tag, must be the limit notice from its start,
# optionally after a short prefix such as "Agent terminated early due to an
# API error: ".
FAILED_REASON = re.compile(r"(?:[A-Za-z ,]{0,80}: )?(?P<notice>You've hit your [A-Za-z0-9 -]{1,30}? limit"
                           r"\s*[·•|]\s*resets\s[^\n<]{1,160})")
FAILED_QUOTE = '" failed: '


def failed_agent_notice(text):
    """The limit notice in the harness's failed-agent notification, or None.

    Accepted only when the whole notification holds exactly one '" failed: ',
    exactly one opening and one closing summary tag, the head matches
    FAILED_AGENT (so the one '" failed: ' is the harness's, right after the
    quoted description), and the part after it up to the closing summary tag
    matches FAILED_REASON in full. A description that carries a quote, a
    second '" failed: ' or a summary tag is refused; a description that
    carries the limit text without them sits before the harness's '" failed: '
    and is never read.
    """
    text = (text or '').strip()
    if text.count(FAILED_QUOTE) != 1 or text.count('<summary>') != 1 or text.count('</summary>') != 1:
        return None
    head = FAILED_AGENT.match(text)
    if not head:
        return None
    reason = text[head.end():text.index('</summary>')]
    match = FAILED_REASON.fullmatch(reason)
    return match.group('notice') if match else None


def anchored_notice(text, reference):
    """A limit notice that the text starts with, or None. See ANCHORED_NOTICE."""
    match = ANCHORED_NOTICE.match((text or '').strip())
    return parse_notice(match.group('notice'), reference) if match else None


def harness_api_error(entry):
    """The harness's own record of a turn that ended on a usage limit.

    It is recognised by its record fields, never by its text: an assistant
    entry the harness synthesised (model "<synthetic>") with isApiErrorMessage
    true and error "rate_limit". A model's reply, a tool result or a fetched
    page that quotes such a record is a string inside another entry and never
    has these fields at the top level.
    """
    return (isinstance(entry, dict) and entry.get('type') == 'assistant'
            and entry.get('isApiErrorMessage') is True and entry.get('error') == 'rate_limit'
            and isinstance(entry.get('message'), dict) and entry['message'].get('model') == '<synthetic>')


def origin_kind(value):
    return value.get('kind') if isinstance(value, dict) else None


def harness_notification(entry):
    """The text of the harness's own task notification, or None.

    Recognised only by fields the harness sets from where the text came from,
    never by the text itself:

      a "user" entry whose origin.kind is "task-notification", with string
      content (a prompt a person types or pastes is written with origin.kind
      "human", or with no origin; a tool result is a "user" entry whose
      content is a list, with no origin);
      an "attachment" entry of type "queued_command" whose commandMode and
      origin.kind are both "task-notification" (the harness's record of a
      notification that arrived during a running turn; a prompt a person
      queues then is written with commandMode "prompt" and origin.kind
      "human").

    The queue's own "queue-operation" records are never read: the harness
    writes a prompt a person queues during a running turn as exactly such a
    record, with no field saying where its text came from.
    """
    if not isinstance(entry, dict):
        return None
    kind = entry.get('type')
    if kind == 'user' and origin_kind(entry.get('origin')) == 'task-notification':
        message = entry.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        return content if isinstance(content, str) else None
    if kind == 'attachment':
        attachment = entry.get('attachment')
        if isinstance(attachment, dict) and attachment.get('type') == 'queued_command' \
                and attachment.get('commandMode') == 'task-notification' \
                and origin_kind(attachment.get('origin')) == 'task-notification':
            prompt = attachment.get('prompt')
            return prompt if isinstance(prompt, str) else None
    return None


def limits_in_transcript(path, since, at):
    """Usage limits the harness itself recorded in a transcript after `since`.

    Two kinds of record only, both identified by their record type and fields:
    the harness's API-error entry, which carries a structured reset time
    (apiErrorParams.rate_limit_info.resetsAt, or quotaLimits.resetsAt), and
    the harness's task notification of an agent that failed on the limit,
    whose summary is read only in its fixed form. Assistant text, user text,
    tool results and tool inputs are never read, whatever they contain.
    """
    found = []
    for entry in transcript_tail(path):
        if not isinstance(entry, dict):
            continue
        when = record_time(entry)
        if when is None or when <= since or when > at + 60:
            continue
        if harness_api_error(entry):
            reset, kind = None, 'unknown'
            for info in ((entry.get('apiErrorParams') or {}).get('rate_limit_info'), entry.get('quotaLimits')):
                if isinstance(info, dict) and isinstance(info.get('resetsAt'), (int, float)) \
                        and not isinstance(info.get('resetsAt'), bool):
                    reset, kind = float(info['resetsAt']), str(info.get('rateLimitType') or 'unknown')[:30]
                    break
            found.append({'kind': kind, 'reset_at': reset, 'source': 'transcript (structured reset time)'})
            continue
        text = harness_notification(entry)
        if text:
            found_notice = failed_agent_notice(text)
            if found_notice:
                notice = parse_notice(found_notice, when) or {'kind': 'unknown', 'reset_at': None}
                notice['source'] = 'transcript (failed agent notice)'
                found.append(notice)
    return found


def usage_reading(config, kind, at):
    """The status-line usage reading's reset time for a window at its limit.

    The file is the one the quota command reads (the status line's
    rate_limits fields). A window counts only when it is used up, or when it
    is the kind of limit that was hit. It is consulted only once the harness
    has reported a limit; it never establishes one by itself.
    """
    path = os.path.expanduser(config.get('usage_file') or '~/.cache/claude-code/usage.json')
    data = read_json(path, {}) or {}
    if not isinstance(data, dict):
        return None
    best = None
    for window in ('five_hour', 'seven_day'):
        meter = data.get(window) or {}
        if not isinstance(meter, dict):
            continue
        reset = meter.get('resets_at')
        used = meter.get('used_percentage') or 0
        if not reset_in_range(reset, at) or not isinstance(used, (int, float)):
            continue
        if used >= 100 or kind == window:
            if best is None or reset > best:
                best = float(reset)
    return best


def find_limit(config, event, record, at):
    """A usage limit that ended this turn or an agent of it, or None.

    A limit is established only by the harness itself: the StopFailure hook's
    input when its error is rate_limit, the harness's API-error entry in the
    transcript, or its notice of an agent that failed on the limit. The reset
    time comes from the first of those that has one inside the accepted
    window; failing that, and only once a limit is established, from the
    status-line usage reading. A limit with no usable reset time is still
    returned, so the tick knows the reset could not be read; a time outside
    the window is reported as such and never scheduled.
    """
    name = event.get('hook_event_name', '')
    hit = name == 'StopFailure' and str(event.get('error')) == 'rate_limit'
    candidates = []
    if hit:
        for text in (event.get('error_details'), event.get('last_assistant_message')):
            notice = anchored_notice(str(text or ''), at)
            if notice and notice.get('reset_at'):
                notice['source'] = 'hook input'
                candidates.append(notice)
                break
    since = record.get('limit_scan_at') or record.get('created_at') or 0
    paths = [event.get('transcript_path')]
    if name == 'SubagentStop':
        paths.append(event.get('agent_transcript_path'))
    for path in paths:
        if path:
            candidates.extend(limits_in_transcript(path, since, at))
    if not candidates and not hit:
        return None
    timed = [c for c in candidates if reset_in_range(c.get('reset_at'), at)]
    if timed:
        return max(timed, key=lambda c: c['reset_at'])
    kind = next((c['kind'] for c in candidates if c.get('kind') and c['kind'] != 'unknown'), 'unknown')
    reset = usage_reading(config, kind, at)
    if reset and reset > at:
        return {'kind': kind, 'reset_at': reset, 'source': 'status-line usage reading'}
    rejected = [c for c in candidates if c.get('reset_at')]
    if rejected:
        return {'kind': kind, 'reset_at': None,
                'source': 'none: the reset time read (%s, from %s) is outside the accepted window' % (
                    stamp(rejected[0]['reset_at']), rejected[0].get('source'))}
    return {'kind': kind, 'reset_at': None, 'source': 'none: the reset time could not be read'}


# --- the one-shot timer --------------------------------------------------------


def unit_name(session_id):
    return 'squad-wake-' + re.sub(r'[^A-Za-z0-9]', '', session_id)[:16]


def schedule(config, record, at_time, source):
    """One transient systemd user timer that fires conductor.sh --scheduled.

    Returns the unit name, or None when systemd is not available, in which
    case the ten-minute tick fires the wake once the time has come.
    """
    systemd_run = os.environ.get('SQUAD_SYSTEMD_RUN') or shutil.which('systemd-run')
    systemctl = os.environ.get('SQUAD_SYSTEMCTL') or shutil.which('systemctl')
    if not systemd_run or not systemctl:
        return None
    unit = unit_name(record['session_id'])
    subprocess.run([systemctl, '--user', 'stop', unit + '.timer'], capture_output=True, timeout=20)
    subprocess.run([systemctl, '--user', 'reset-failed', unit + '.service', unit + '.timer'],
                   capture_output=True, timeout=20)
    when = dt.datetime.fromtimestamp(at_time, dt.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    script = Path(__file__).resolve().parent / 'conductor.sh'
    command = [systemd_run, '--user', '--unit', unit, '--collect',
               '--description', 'Squad: one wake after a usage-limit reset (%s)' % source,
               '--on-calendar', when, '--timer-property=AccuracySec=5s']
    for key in ('PATH', 'HOME', 'SQUAD_PROJECT_DIR', 'SQUAD_SETTINGS', 'SQUAD_SCRATCH_ROOT', 'SQUAD_CONDUCTOR_LOG',
                'SQUAD_USAGE_FILE', 'SQUAD_CONDUCTOR_BOARD_JSON'):
        if os.environ.get(key):
            command.append('--setenv=%s=%s' % (key, os.environ[key]))
    if not os.environ.get('SQUAD_SETTINGS') and config.get('_file'):
        command.append('--setenv=SQUAD_SETTINGS=%s' % config['_file'])
    command += ['/usr/bin/env', 'bash', str(script), '--scheduled', record['session_id']]
    out = subprocess.run(command, capture_output=True, text=True, timeout=20)
    return unit if out.returncode == 0 else None


def cancel(record):
    systemctl = os.environ.get('SQUAD_SYSTEMCTL') or shutil.which('systemctl')
    if systemctl and record.get('session_id'):
        subprocess.run([systemctl, '--user', 'stop', unit_name(record['session_id']) + '.timer'],
                       capture_output=True, timeout=20)


def cancel_pending(config):
    """Stop every pending one-shot and clear it from its record. Returns how many.

    Switching waking off, or setting a hold, calls this, so a timer made
    before cannot fire later. A timer that fires anyway (one made by hand, or
    one this could not stop) meets the same hold or setting and does nothing.
    """
    cancelled = 0
    try:
        paths = sorted(sessions_dir(config).glob('*.json'))
    except OSError:
        return 0
    for path in paths:
        record = read_json(path)
        if not isinstance(record, dict) or not (record.get('scheduled') or {}).get('at'):
            continue
        with Locked(path):
            record = read_json(path)
            if not isinstance(record, dict) or not (record.get('scheduled') or {}).get('at'):
                continue
            try:
                cancel(record)
            except (OSError, subprocess.SubprocessError):
                pass
            record['scheduled'] = None
            write_json(path, record)
            cancelled += 1
    return cancelled


def margin_seconds(config):
    return 60 * setting_int(config, 'conductor_wake_after_reset_minutes', 2)


def handle_limit(config, record, limit, at):
    """Record a limit and schedule its one wake. Returns the log line, or None."""
    record['limit'] = {'kind': limit.get('kind'), 'reset_at': limit.get('reset_at'),
                       'source': limit.get('source'), 'seen_at': at}
    if record.get('zellij_session') != conductor_session(config):
        return None
    if not limit.get('reset_at'):
        return ('skip', 'usage limit (%s) seen, but no reset time was accepted (%s); the ten-minute '
                'tick wakes the session with its backoff' % (limit.get('kind'), limit.get('source')))
    if hold_in_force(config, at):
        if (record.get('scheduled') or {}).get('at'):
            cancel(record)
        record['scheduled'] = None
        return ('skip', 'usage limit (%s) until %s, but a hold is in force: no wake is scheduled' % (
            limit.get('kind'), stamp(limit['reset_at'])))
    if not wake_enabled(config):
        if (record.get('scheduled') or {}).get('at'):
            cancel(record)
        record['scheduled'] = None
        return None
    repeats = setting_int(config, 'conductor_wake_limit_repeats', 3)
    if record.get('limit_wakes', 0) >= repeats:
        record['scheduled'] = None
        return ('skip', 'usage limit (%s) until %s again after %d scheduled wakes: the repeat cap is '
                'reached; the ten-minute tick takes over' % (limit.get('kind'), stamp(limit['reset_at']), repeats))
    fire_at = max(limit['reset_at'] + margin_seconds(config), at + 60)
    current = record.get('scheduled') or {}
    if current.get('at') and abs(current['at'] - fire_at) < 30:
        return None
    unit = schedule(config, record, fire_at, limit.get('source'))
    record['scheduled'] = {'at': fire_at, 'unit': unit, 'source': limit.get('source'), 'defers': 0,
                           'kind': limit.get('kind')}
    how = 'systemd timer %s' % unit if unit else 'no systemd timer could be made, so the ten-minute tick fires it'
    return ('timer', 'scheduled wake at %s, source %s, after the %s limit resets at %s (%s)' % (
        stamp(fire_at), limit.get('source'), limit.get('kind'), stamp(limit['reset_at']), how))


# --- the hook: one activity record per harness session -------------------------


def harness_process():
    """The nearest ancestor called claude, with its start time, or (None, None).

    The start time guards against a reused process id: a record whose process
    is gone, or whose id now names another process, belongs to a dead session.
    A record whose process could not be found is never typed into (see
    select_record). SQUAD_HARNESS_COMM names another process, for tests.
    """
    wanted = os.environ.get('SQUAD_HARNESS_COMM') or 'claude'
    pid = os.getppid()
    for _ in range(8):
        if pid <= 1:
            break
        try:
            comm = Path('/proc/%d/comm' % pid).read_text().strip()
            stat = Path('/proc/%d/stat' % pid).read_text()
        except OSError:
            break
        fields = stat[stat.rfind(')') + 2:].split()
        if comm == wanted:
            return pid, fields[19]
        pid = int(fields[1])
    return None, None


def process_alive(pid, started):
    if not pid or not started:
        return False
    try:
        stat = Path('/proc/%d/stat' % int(pid)).read_text()
    except (OSError, ValueError):
        return False
    return stat[stat.rfind(')') + 2:].split()[19] == str(started)


def apply_event(record, event, at):
    """Fold one hook event into a session's record. Pure, for the tests."""
    name = event.get('hook_event_name', '')
    subagent = bool(event.get('agent_id'))
    record['last_event'] = name
    record['last_activity_at'] = at
    record['updated_at'] = at
    for key in ('transcript_path', 'cwd'):
        if event.get(key) and not subagent:
            record[key] = event[key]

    def pending():
        tasks = event.get('background_tasks')
        crons = event.get('session_crons')
        if isinstance(tasks, list):
            record['pending_background'] = len(tasks)
        if isinstance(crons, list):
            record['pending_crons'] = len(crons)

    if name == 'SessionStart':
        record.setdefault('started_at', at)
        record['ended_at'] = None
        record['source'] = event.get('source', '')
    elif name == 'SessionEnd':
        record['ended_at'] = at
        record['end_reason'] = event.get('reason', '')
    elif name == 'UserPromptSubmit' and not subagent:
        record['last_prompt_at'] = at
        record['dialog'] = None
        if MARKER in str(event.get('prompt', ''))[:4000]:
            record['last_wake_prompt_at'] = at
        else:
            record['last_other_prompt_at'] = at
    elif name == 'Stop' and not subagent:
        record['last_stop_at'] = at
        record['stop_kind'] = 'stop'
        record['stop_error'] = None
        record['dialog'] = None
        pending()
    elif name == 'StopFailure' and not subagent:
        record['last_stop_at'] = at
        record['stop_kind'] = 'failure'
        record['stop_error'] = str(event.get('error') or 'unknown')[:40]
        record['dialog'] = None
    elif name == 'SubagentStop':
        pending()
    elif name == 'PermissionRequest' and not subagent:
        record['dialog'] = {'kind': 'permission', 'at': at}
    elif name == 'Elicitation' and not subagent:
        record['dialog'] = {'kind': 'elicitation', 'at': at}
    elif name == 'PreToolUse' and not subagent and event.get('tool_name') == 'AskUserQuestion':
        record['dialog'] = {'kind': 'question', 'at': at}
    elif name in ('PostToolUse', 'PostToolUseFailure', 'PostToolBatch', 'PermissionDenied') and not subagent:
        record['dialog'] = None
    elif name == 'Notification':
        kind = event.get('notification_type', '')
        if kind == 'idle_prompt':
            record['idle_prompt_at'] = at
        elif kind in ('permission_prompt', 'elicitation_dialog', 'elicitation_url_dialog'):
            record['dialog'] = {'kind': kind, 'at': at}
    return record


def turn_boundary(config, record, event, at):
    """At the end of a turn or of an agent: look for a usage limit.

    The management session is never woken, so a limit there schedules
    nothing: a message delivered during it stays unacked in the relay and is
    sent again by the work session.
    """
    name = event.get('hook_event_name', '')
    if name not in ('Stop', 'StopFailure', 'SubagentStop') or record.get('role') == 'management':
        return None
    limit = find_limit(config, event, record, at)
    record['limit_scan_at'] = at
    if limit:
        return handle_limit(config, record, limit, at)
    if name == 'Stop' and record.get('limit_wakes') and (record.get('last_wake_prompt_at') or 0) > (
            (record.get('limit') or {}).get('seen_at') or 0):
        # The session answered a scheduled wake without meeting the limit
        # again: the repeats are over.
        record['limit_wakes'] = 0
    return None


def pm_dir(config):
    """<runtime>/pm, where the Project Manager launcher keeps one record per role."""
    runtime = config.get('runtime_dir') or str(config.get('scratch_root') or '~/.cache/squad-scratch') + '/runtime'
    return Path(os.path.expanduser(runtime)) / 'pm'


def pm_record(config, role):
    record = read_json(pm_dir(config) / (role + '.json'))
    return record if isinstance(record, dict) else None


def pm_role(config, session_id):
    """The launcher's role for this session, or None.

    Only an exact match counts: the role and launch the launcher set in the
    environment, and the session id its record holds. A session started from
    inside a role session inherits the variables but has another session id.
    """
    role, launch = os.environ.get('SQUAD_PM_ROLE'), os.environ.get('SQUAD_PM_LAUNCH')
    if role not in ('management', 'work', 'single') or not launch:
        return None
    record = pm_record(config, role) or {}
    return role if record.get('launch_id') == launch and record.get('session_id') == session_id else None


def screen_name(config, record):
    """The name the launcher gave this record's session (-n NAME), or None.

    Only a role the launcher recorded for this very session counts: its record
    names the same session id."""
    role = record.get('role')
    if role not in ('work', 'single'):
        return None
    launched = pm_record(config, role) or {}
    name = launched.get('name')
    return name if launched.get('session_id') == record.get('session_id') and isinstance(name, str) and name else None


def work_session(config):
    """The zellij session the work (or single) role runs in, from its record; else conductor_session."""
    role = 'single' if str(config.get('pm_sessions') or 'two').strip().lower() == 'one' else 'work'
    return (pm_record(config, role) or {}).get('zellij_session') or conductor_session(config)


def cmd_hook(_args):
    raw = sys.stdin.read() if not sys.stdin.isatty() else ''
    if os.environ.get('SQUAD_MEETING_ID'):
        return 0
    try:
        event = json.loads(raw or '{}')
    except ValueError:
        return 0
    session_id = str(event.get('session_id') or '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', session_id):
        return 0
    config = load_settings()
    if not config.get('_file'):
        return 0
    path = sessions_dir(config) / (session_id + '.json')
    at = now()
    line = None
    with Locked(path):
        record = read_json(path, {}) or {}
        if not record:
            pid, started = harness_process()
            record = {'session_id': session_id, 'created_at': at,
                      'zellij_session': os.environ.get('ZELLIJ_SESSION_NAME', ''),
                      'zellij_pane': os.environ.get('ZELLIJ_PANE_ID', ''),
                      'harness_pid': pid, 'harness_started': started}
        elif event.get('hook_event_name') == 'SessionStart':
            # --resume keeps the session id, so a resumed session runs in a new
            # pane under a new process. Without this the conductor looks for it
            # in the old pane and never wakes it. The role stays as recorded.
            if os.environ.get('ZELLIJ_PANE_ID'):
                record['zellij_session'] = os.environ.get('ZELLIJ_SESSION_NAME', '')
                record['zellij_pane'] = os.environ['ZELLIJ_PANE_ID']
            pid, started = harness_process()
            if pid:
                record['harness_pid'], record['harness_started'] = pid, started
        if 'role' not in record:
            record['role'] = pm_role(config, session_id)
        apply_event(record, event, at)
        try:
            line = turn_boundary(config, record, event, at)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            line = ('failed', 'reading a usage limit at the end of a turn: %s' % error)
        write_json(path, record)
    if line:
        log(config, *line)
    if event.get('hook_event_name') == 'SessionStart':
        prune(sessions_dir(config), time.time())
    return 0


def prune(directory, at, keep=7 * 86400):
    try:
        for path in directory.glob('*.json'):
            if at - path.stat().st_mtime > keep:
                path.unlink(missing_ok=True)
                Path(str(path) + '.lock').unlink(missing_ok=True)
    except OSError:
        pass


# --- the hold -----------------------------------------------------------------


def parse_until(text):
    text = text.strip()
    if re.fullmatch(r'\d{9,11}', text):
        return float(text)
    out = subprocess.run(['date', '-u', '-d', text, '+%s'], capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout.strip().isdigit():
        raise ValueError('cannot read "%s" as a time; try "2030-01-31 18:00 UTC" or "+2 hours"' % text)
    return float(out.stdout.strip())


def hold_in_force(config, at, tidy=True):
    """The hold, or None. A hold whose end time has passed lapses and is removed.

    A file that is empty or not JSON is a hold set by hand ("touch
    conductor.hold"): it is in force until somebody removes it. A hold that
    cannot be read, or whose end time is not a number, is in force too (it
    fails closed) and says so in its reason, which every skip line logs.
    """
    path = hold_path(config)
    if not path.exists() and not path.is_symlink():
        return None
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return {'reason': 'the hold file exists but cannot be read, so it counts as in force', 'until': None}
    try:
        hold = json.loads(text) if text.strip() else None
    except ValueError:
        hold = None
    if not isinstance(hold, dict):
        return {'reason': text.strip().splitlines()[0][:200] if text.strip() else
                'set by hand, no reason given', 'until': None}
    reason = hold.get('reason')
    reason = str(reason).replace('\n', ' ')[:300] if reason else 'no reason given'
    until = hold.get('until')
    if until is None or until == '':
        return {'reason': reason, 'until': None}
    if isinstance(until, bool) or not isinstance(until, (int, float, str)):
        until = None
    else:
        try:
            until = float(until)
        except ValueError:
            until = None
    if until is None or until != until or until in (float('inf'), float('-inf')):
        return {'reason': '%s; the hold file\'s end time cannot be read, so it counts as in force until '
                'released' % reason, 'until': None}
    if at >= until:
        if tidy:
            path.unlink(missing_ok=True)
        return None
    return {'reason': reason, 'until': until}


def describe_hold(hold):
    until = 'until %s' % stamp(float(hold['until'])) if hold.get('until') else 'until released'
    return '%s (%s)' % (hold.get('reason') or 'no reason given', until)


def cmd_hold(args):
    config = load_settings()
    at = now()
    reason = ' '.join(args.reason).strip()
    if not reason:
        print('squad.sh hold: say why, for example squad.sh hold "waiting for the decider on #12"', file=sys.stderr)
        return 1
    until = None
    if args.until:
        try:
            until = parse_until(args.until)
        except ValueError as error:
            print('squad.sh hold: %s' % error, file=sys.stderr)
            return 1
        if until <= at:
            print('squad.sh hold: the end time is already past', file=sys.stderr)
            return 1
    hold = {'reason': reason[:300], 'until': until, 'set_at': at}
    write_json(hold_path(config), hold)
    print('hold: %s' % describe_hold(hold))
    cancelled = cancel_pending(config)
    if cancelled:
        print('%d pending scheduled wake(s) cancelled.' % cancelled)
    print('The conductor neither starts, schedules, fires nor wakes a session while it is in force. '
          'Release it with squad.sh release.')
    return 0


def cmd_release(_args):
    config = load_settings()
    path = hold_path(config)
    # lexists, not exists: a hold that is a dangling symbolic link counts as
    # in force (see hold_in_force), so it must be releasable too. unlink
    # removes the link itself and never follows it.
    if not os.path.lexists(path):
        print('No hold is in force.')
        return 0
    path.unlink()
    print('Hold released. The conductor may start or wake a session again.')
    return 0


def cmd_hold_status(_args):
    """One line for squad.sh settings; exit 0 when a hold is in force."""
    try:
        config = load_settings()
        hold = hold_in_force(config, now(), tidy=False)
        line = describe_hold(hold) if hold else None
    except Exception as error:  # noqa: BLE001 -- any failure here must hold, not release
        print('the hold could not be read (%s), so it counts as in force' % type(error).__name__)
        return 0
    if line:
        print(line)
        return 0
    print('none')
    return 1


# --- the pane -----------------------------------------------------------------

SGR = re.compile(r'\x1b\[([0-9;:]*)m')
OTHER_ESCAPE = re.compile(r'\x1b(?:\[[0-9;:?]*[A-Za-ln-z]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][A-Za-z0-9])')


def visible(line):
    """The text and, per character, whether it is drawn dim (a placeholder)."""
    line = OTHER_ESCAPE.sub('', line)
    chars, dims = [], []
    dim = False
    position = 0
    for match in SGR.finditer(line):
        for char in line[position:match.start()]:
            chars.append(char)
            dims.append(dim)
        codes = re.split('[;:]', match.group(1)) or ['0']
        index = 0
        while index < len(codes):
            code = codes[index] or '0'
            if code == '0':
                dim = False
            elif code in ('2', '90'):
                dim = True
            elif code in ('22', '39'):
                dim = False
            elif code in ('38', '48') and index + 1 < len(codes):
                if codes[index + 1] == '5' and index + 2 < len(codes):
                    if code == '38':
                        try:
                            dim = 240 <= int(codes[index + 2]) <= 249 or int(codes[index + 2]) == 8
                        except ValueError:
                            pass
                    index += 2
                elif codes[index + 1] == '2':
                    index += 4
            index += 1
        position = match.end()
    for char in line[position:]:
        chars.append(char)
        dims.append(dim)
    return ''.join(chars), dims


def is_rule(text):
    text = text.strip()
    return len(text) >= 20 and set(text) <= set('─━-')


# A session started with -n NAME (the two-session launcher names both) draws
# the name in the top rule of its input box: a run of rule characters, the
# name, and one or more rule characters. Only the opening rule may carry it,
# and only the name of the session the record belongs to (see screen_name):
# any other label, such as a build tool's banner, is not an input box.
LABELLED_RULE = re.compile(r'[─━]{10,} (\S+) [─━]+')


def is_opening_rule(text, name=None):
    if is_rule(text):
        return True
    labelled = LABELLED_RULE.fullmatch(text.strip())
    return bool(name and labelled and labelled.group(1) == name)


def classify_screen(dump, name=None):
    """What the harness's pane shows: idle, typed, busy, limit, dialog or unknown.

    Returns (state, detail). Only "idle" lets a wake be typed. The checks read
    Claude Code's terminal interface, which is not a documented contract, so
    anything not recognised stops the wake.
    """
    state, detail, _typed = read_screen(dump, name)
    return state, detail


# How many lines may follow the input box's closing rule: the harness's mode
# and shortcut hint, a status line of a few lines. Anything longer is not the
# idle layout, so it stops the wake.
MAX_STATUS_LINES = 4
# Below the status lines the harness may draw its agent panel while agents
# run: a blank line, the main session's line ("● main") and one line per
# agent ("◯ name  what it is doing  time · tokens"), each opening with one of
# these bullets. It is recognised only as a whole, at the very bottom, with
# at most MAX_AGENT_LINES agents; its lines still face every check below the
# box, so a dialog or a menu drawn there still stops the wake.
AGENT_BULLETS = '●◯◉○'
PANEL_MAIN = re.compile(r'\s*[' + AGENT_BULLETS + r']\s+main\s*$')
PANEL_AGENT = re.compile(r'\s*[' + AGENT_BULLETS + r']\s+\S')
MAX_AGENT_LINES = 12
# How far up from the bottom of the screen a dialog marker is looked for.
DIALOG_SCAN_LINES = 40
# A numbered line: inside the input box or below it, any such line is a
# dialog's choices.
NUMBERED_CHOICE = re.compile(r'\s*❯?\s*\d+\.\s')
# Above the box a reply may end in a numbered list, so there a numbered line
# counts as a dialog only when the selector arrow comes before the number, as
# the harness draws the focused choice. A reply that quotes a dialog verbatim,
# arrow and all, also stops the wake: a safe false refusal.
SELECTED_CHOICE = re.compile(r'\s*❯\s*\d+\.\s')
# Words the harness's dialogs and menus draw, looked for above and below the
# box. Model output that happens to hold one of them also stops the wake:
# when in doubt, no key is sent.
DIALOG_MARKERS = (
    ('a menu hint', re.compile(r'\bEsc to (?:cancel|go back|exit|close)\b|\bEnter to (?:confirm|select|continue|submit)'
                               r'\b|\bPress Enter\b|\bTab to amend\b|↑/↓|\bto navigate\b', re.I)),
    ('a yes or no prompt', re.compile(r'\((?:y/n|yes/no)\)|\[(?:y/n)\]', re.I)),
    ('a permission choice', re.compile(r"\bdon't ask again\b|\btell Claude what to do\b", re.I)),
)


def dialog_marker(text, below=False):
    """The name of the first dialog marker the line matches, or None.

    `below` says the line is below the input box, where any numbered line
    counts; above it only a numbered line with the selector arrow does.
    """
    if (NUMBERED_CHOICE if below else SELECTED_CHOICE).match(text):
        return 'numbered choices'
    for name, pattern in DIALOG_MARKERS:
        if pattern.search(text):
            return name
    return None


def read_screen(dump, name=None):
    """classify_screen, plus the text the input box holds ('' when none).

    The input box counts only in the idle layout, and anything else fails
    closed as "dialog": exactly one box is visible; it is the last thing on
    the screen, with at most MAX_STATUS_LINES lines after its closing rule
    and, below them, at most the harness's agent panel (agent_panel), none
    of them a rule, a prompt line or a numbered line; no line inside it
    shows numbered choices; and none of the last DIALOG_SCAN_LINES lines
    above it shows the selector arrow before a number, a menu hint, a yes or
    no prompt or a permission choice (the same words refuse below it). The
    same test applies before the paste and after it.
    """
    lines = dump.replace('\r', '').split('\n')
    plain = [visible(line)[0] for line in lines]
    while plain and not plain[-1].strip():
        plain.pop()
    if not plain:
        return 'unknown', 'the pane is blank', ''
    tail = '\n'.join(plain[-DIALOG_SCAN_LINES:])
    if 'esc to interrupt' in tail.lower():
        return 'busy', 'the pane shows a turn running (esc to interrupt)', box_text(lines, plain, name)
    if re.search(r'Usage limit reached|Continuing automatically at|Continuing shortly', tail):
        return 'limit', 'the pane shows the harness waiting for a usage limit to reset', box_text(lines, plain, name)
    boxes = input_boxes(plain, name)
    if not boxes:
        return 'dialog', 'no empty input prompt is visible: a dialog, a menu or another program may be in front', ''
    if len(boxes) > 1:
        return 'dialog', ('%d input boxes are visible, so which one is live is not known: a dialog with a text '
                          'field may be open' % len(boxes)), typed_in(lines, boxes[-1])
    box = boxes[0]
    # What the box holds goes with every refusal, for the log line only:
    # nothing but "typed" or "idle" ever lets a key be sent.
    shown = typed_in(lines, box)
    after = plain[box[1] + 1:]
    # The agent panel, when the harness draws one, does not count as status lines.
    panel = agent_panel(after)
    if len(after) - panel > MAX_STATUS_LINES:
        return 'dialog', ('the input box is not the last thing on the screen: %d lines follow it, more than the '
                          '%d status lines allowed%s' % (len(after), MAX_STATUS_LINES,
                                                         ' and an agent panel of %d' % panel if panel else '')), shown
    if any(is_rule(line) or line.lstrip().startswith('❯') for line in after):
        return 'dialog', 'a rule or a prompt line follows the input box: the layout is not the idle one', shown
    if any(NUMBERED_CHOICE.match(plain[j]) for j in range(box[0], box[1])):
        return 'dialog', 'the prompt area shows numbered choices: a dialog is open', shown
    for j in range(max(0, len(plain) - DIALOG_SCAN_LINES), len(plain)):
        if box[0] - 1 <= j <= box[1]:
            continue
        below = j > box[1]
        marker = dialog_marker(plain[j], below=below)
        if marker:
            return 'dialog', 'a line %s the input box shows %s: a dialog or menu may be open' % (
                'below' if below else 'above', marker), shown
    if shown.strip():
        return 'typed', 'the input prompt already holds typed text', shown
    return 'idle', 'an empty input prompt', ''


def agent_panel(after):
    """How many of the last lines after the input box are the harness's agent
    panel (0 when there is none): the main session's line, its agents' lines
    below it, and the one blank line above it."""
    end = len(after)
    start = end
    while start > 0 and PANEL_AGENT.match(after[start - 1]) and not PANEL_MAIN.match(after[start - 1]):
        start -= 1
    if start == 0 or not PANEL_MAIN.match(after[start - 1]) or end - start > MAX_AGENT_LINES:
        return 0
    start -= 1
    if start > 0 and not after[start - 1].strip():
        start -= 1
    return end - start


def input_boxes(plain, name=None):
    """Every candidate input box: a rule, a line that starts with the prompt
    sign, any continuation lines, then another rule within 30 lines.
    Returns a list of (first line, closing rule), top to bottom."""
    boxes = []
    for index in range(1, len(plain)):
        if plain[index].lstrip().startswith('❯') and is_opening_rule(plain[index - 1], name):
            end = next((j for j in range(index + 1, min(len(plain), index + 30)) if is_rule(plain[j])), None)
            if end is not None:
                boxes.append((index, end))
    return boxes


def input_box(plain, name=None):
    """The last candidate input box, or None (used only to report what a box
    holds, never to decide that typing is safe)."""
    boxes = input_boxes(plain, name)
    return boxes[-1] if boxes else None


def typed_in(lines, box):
    """The text drawn in the input box, without dim placeholder characters."""
    typed = ''
    for j in range(box[0], box[1]):
        text, dims = visible(lines[j])
        start = text.find('❯') + 1 if j == box[0] else 0
        typed += ''.join(char for char, dim in zip(text[start:], dims[start:]) if not dim)
    return typed


def box_text(lines, plain, name=None):
    box = input_box(plain, name)
    return typed_in(lines, box) if box else ''


def same_text(shown, text):
    """Whether the input box shows exactly `text`, allowing for line wrapping."""
    squash = lambda value: re.sub(r'\s+', '', value)  # noqa: E731
    return bool(text) and squash(shown) == squash(text)


# --- zellij -------------------------------------------------------------------


def zellij(session, *args, timeout=15):
    command = shlex.split(os.environ.get('SQUAD_ZELLIJ', 'zellij')) + ['--session', session, 'action', *args]
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


def tab_panes(session, tab):
    out = zellij(session, 'list-panes', '--json', '--all')
    if out.returncode != 0:
        raise RuntimeError('could not list the panes of session %s' % session)
    panes = json.loads(out.stdout or '[]')
    return [p for p in panes if p.get('tab_name') == tab and not p.get('is_plugin') and not p.get('exited')]


def screen_read(session, pane, name=None):
    """(state, detail, text in the input box) of the pane."""
    try:
        out = zellij(session, 'dump-screen', '--ansi', '--pane-id', 'terminal_%s' % pane)
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown', 'the pane could not be read', ''
    if out.returncode != 0:
        return 'unknown', 'the pane could not be read', ''
    return read_screen(out.stdout, name)


def screen(session, pane, name=None):
    state, detail, _typed = screen_read(session, pane, name)
    return state, detail


class ScreenChanged(Exception):
    """The pane no longer showed the pasted text alone after the paste."""


def type_into(session, pane, text, name=None):
    """Paste the text, check the pane again, and only then press Enter.

    The order is: paste, pause, read the pane, press Enter at once. Enter is
    pressed only when that read passes the same layout test as the read
    before the paste (see read_screen) and shows the input box holding
    exactly the pasted text. Otherwise no key at all is sent (not Enter, not
    anything to clear the box), because keys sent into a screen that is not
    understood could answer a dialog.

    Two windows remain. A dialog that opens between the first read and the
    paste receives the pasted text as typing (the paste is one bracketed
    block with no Enter in it), and the second read then refuses Enter. A
    dialog that opens between the second read and Enter, one zellij call
    (tens of milliseconds), receives the Enter. See the guide's security note.
    """
    pane_id = 'terminal_%s' % pane
    if zellij(session, 'paste', '--pane-id', pane_id, text).returncode != 0:
        raise RuntimeError('zellij could not paste into %s' % pane_id)
    time.sleep(env_seconds('SQUAD_CONDUCTOR_TYPE_PAUSE', 0.5))
    state, detail, shown = screen_read(session, pane, name)
    if state != 'typed' or not same_text(shown, text):
        if same_text(shown, text):
            left = 'the pasted text was left in the input box, unsubmitted'
        elif text and re.sub(r'\s+', '', text) in re.sub(r'\s+', '', shown):
            left = 'the pasted text was left in the input box beside other text, unsubmitted'
        else:
            left = 'the pasted text is not in the input box as pasted'
        raise ScreenChanged('screen changed after paste: %s; %s; no key was pressed' % (detail if state != 'typed'
                            else 'the input box holds other text', left))
    if zellij(session, 'send-keys', '--pane-id', pane_id, 'Enter').returncode != 0:
        raise RuntimeError('zellij could not press Enter in %s' % pane_id)


# --- the board ----------------------------------------------------------------


def board_items(script_dir):
    staged = os.environ.get('SQUAD_CONDUCTOR_BOARD_JSON')
    if staged:
        return json.loads(Path(staged).read_text())
    out = subprocess.run(['bash', str(script_dir / 'runtime.sh'), 'board-read'],
                         capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError('the board could not be read')
    return json.loads(out.stdout)


def count_in_progress(items, status_field):
    return sum(1 for item in items
               if not item.get('archived') and item.get('number') is not None
               and str((item.get('fields') or {}).get(status_field, '')) in WAKE_STATUSES)


# --- shared by the tick and the scheduled wake ---------------------------------


def select_record(config, session, pane_ids):
    """The live record for one of these panes, or (None, why)."""
    records = []
    for path in sessions_dir(config).glob('*.json'):
        record = read_json(path)
        if not isinstance(record, dict):
            continue
        if record.get('zellij_session') != session or str(record.get('zellij_pane')) not in pane_ids:
            continue
        records.append(record)
    if not records:
        return None, 'no activity record for the pane: the hooks of Squad 0.8.0 or later have not run in it yet'
    newest = max(records, key=lambda r: (r.get('started_at') or r.get('created_at') or 0, r.get('updated_at') or 0))
    if newest.get('role') == 'management':
        # Defence in depth: the management session is never typed into.
        return None, 'the pane holds the management session, which the conductor never wakes'
    if newest.get('ended_at'):
        return None, 'the newest activity record for the pane is of a session that ended at %s' % stamp(newest['ended_at'])
    if not newest.get('harness_pid'):
        # Fail closed: without the process the record cannot be tied to the
        # session now in the pane, and the screen check alone only shows that
        # some input box is there, not whose it is.
        return None, ('the newest activity record for the pane names no harness process (the hooks could not '
                      'find it), so it is not trusted for typing')
    if not process_alive(newest.get('harness_pid'), newest.get('harness_started')):
        return None, 'the newest activity record for the pane belongs to a harness process that is no longer running'
    return newest, ''


def busy_reason(record, at):
    """Why a wake must not be typed now, from the record alone, or ''."""
    last_prompt = record.get('last_prompt_at') or 0
    last_stop = record.get('last_stop_at') or 0
    quiet = at - max(last_stop, record.get('last_activity_at') or 0, record.get('started_at') or 0)
    if last_prompt > last_stop and quiet < env_seconds('SQUAD_CONDUCTOR_STALE_TURN', 5400):
        # A turn the owner interrupts with Esc fires no Stop, so it would read
        # as running for ever; long silence turns it into "ended".
        return 'a turn is running, last activity %s ago' % duration(quiet)
    dialog = record.get('dialog')
    if dialog:
        return 'a %s dialog is waiting for an answer since %s' % (dialog.get('kind', 'dialog'), stamp(dialog.get('at')))
    return ''


def record_path(config, record):
    return sessions_dir(config) / (record['session_id'] + '.json')


def deliver(config, session, tab, record, text, dry_run, summary):
    """Read the board and the pane, then type. Returns (outcome, reason, typed).

    `typed` is True when the message was entered, 'pasted' when it was pasted
    but Enter was withheld because the screen changed, and False otherwise.
    """
    script_dir = Path(__file__).resolve().parent
    try:
        in_progress = count_in_progress(board_items(script_dir), config.get('status_field') or 'Status')
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
        return 'skip', '%s, but the board could not be read' % summary, False
    if in_progress == 0:
        return 'skip', '%s, but nothing is In progress on the board' % summary, False
    summary = '%s with %d In progress' % (summary, in_progress)
    pane = str(record.get('zellij_pane'))
    name = screen_name(config, record)
    state, detail = screen(session, pane, name)
    if state != 'idle':
        return 'busy', '%s, but not typing: %s' % (summary, detail), False
    if dry_run:
        return 'dry-run', 'would type the resume message into pane %s of tab %r: %s' % (pane, tab, summary), False
    try:
        type_into(session, pane, text, name)
    except ScreenChanged as error:
        return 'failed', '%s; %s' % (error, summary), 'pasted'
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        return 'failed', '%s; %s' % (summary, error), False
    time.sleep(env_seconds('SQUAD_CONDUCTOR_VERIFY_PAUSE', 2))
    after, _ = screen(session, pane, name)
    if after == 'typed':
        return 'wake', '%s; typed into pane %s of tab %r, but the prompt still holds it' % (summary, pane, tab), True
    return 'wake', '%s; resume message typed into pane %s of tab %r' % (summary, pane, tab), True


def cancelled_note(config):
    count = cancel_pending(config)
    return '; %d pending scheduled wake(s) cancelled' % count if count else ''


def preflight(config, session, tab, at, alive_for=None):
    """The checks every wake shares. Returns (record, text, steps) or a skip."""
    alive = 'a tab named %r is open in session %r' % (tab, session)
    if alive_for is not None:
        alive += ', seen alive for %ss' % alive_for
    hold = hold_in_force(config, at)
    if hold:
        return ('skip', 'hold: %s%s' % (describe_hold(hold), cancelled_note(config)))
    if not wake_enabled(config):
        return ('skip', 'session alive: %s; waking is off in the settings%s' % (alive, cancelled_note(config)))
    steps = after_minutes(config)
    if steps is None:
        return ('skip', 'session alive: conductor_wake_after_minutes cannot be read; no wake is sent')
    text, problem = wake_message(config)
    if text is None:
        return ('skip', 'session alive: %s; no wake is sent' % problem)
    try:
        panes = tab_panes(session, tab)
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
        return ('skip', 'session alive: %s; its panes could not be listed' % alive)
    pane_ids = {str(p.get('id')) for p in panes}
    if not pane_ids:
        return ('skip', 'session alive: %s, but it holds no running terminal pane' % alive)
    record, why = select_record(config, session, pane_ids)
    if record is None:
        return ('skip', 'session alive: %s; %s' % (alive, why))
    return record, text, steps


# --- the scheduled wake ---------------------------------------------------------


def fire(config, session_id, dry_run=False, at=None):
    """The one wake after a usage-limit reset. Returns (outcome, reason)."""
    at = now() if at is None else at
    session, tab = work_session(config), conductor_tab(config)
    checked = preflight(config, session, tab, at)
    if len(checked) == 2:
        outcome, reason = checked
        if reason.startswith('hold: ') or 'waking is off' in reason:
            reason = 'scheduled wake does nothing: ' + reason
        return outcome, reason
    record, text, _steps = checked
    if record.get('session_id') != session_id:
        return 'skip', ('scheduled wake for a session that is no longer the one in tab %r; the tick '
                        'looks after the session there' % tab)
    path = record_path(config, record)
    scheduled = record.get('scheduled') or {}
    limit = record.get('limit') or {}
    if reset_ahead(limit, at):
        return 'skip', 'scheduled wake: the usage limit now resets at %s, a later wake is due' % stamp(limit['reset_at'])
    summary = 'scheduled wake after the %s limit reset (source %s)' % (
        scheduled.get('kind') or limit.get('kind') or 'usage', scheduled.get('source') or limit.get('source'))
    busy = busy_reason(record, at)
    if busy:
        outcome, reason, typed = 'busy', '%s, but not typing: %s' % (summary, busy), False
    else:
        outcome, reason, typed = deliver(config, session, tab, record, text, dry_run, summary)
    with Locked(path):
        record = read_json(path, record) or record
        if typed is True:
            record['scheduled'] = None
            record['limit_wakes'] = record.get('limit_wakes', 0) + 1
        elif (outcome == 'busy' or typed == 'pasted') and not dry_run:
            defers = (record.get('scheduled') or {}).get('defers', 0) + 1
            if defers > MAX_DEFERS:
                record['scheduled'] = None
                outcome, reason = ('failed' if typed == 'pasted' else 'skip',
                                   '%s; given up after %d deferrals, the tick takes over' % (reason, MAX_DEFERS))
            else:
                again = at + DEFER_SECONDS
                unit = schedule(config, record, again, scheduled.get('source') or 'deferral')
                record['scheduled'] = dict(scheduled, at=again, unit=unit, defers=defers)
                outcome, reason = ('failed' if typed == 'pasted' else 'skip',
                                   '%s; deferred to %s (%d of %d)' % (reason, stamp(again), defers, MAX_DEFERS))
        elif not dry_run:
            record['scheduled'] = None
        write_json(path, record)
    return outcome, reason


# --- the ten-minute backstop ----------------------------------------------------


def current_wakes(config, record):
    """The backstop's wake count for this idle period. A prompt from anyone else ends it."""
    wakes = read_json(wakes_path(config), {}) or {}
    if wakes.get('session_id') != record.get('session_id'):
        return {}
    if (record.get('last_other_prompt_at') or 0) > (wakes.get('last_at') or 0):
        return {}
    return wakes


DEFAULT_BACKGROUND_GRACE_MINUTES = 45


def background_grace(config):
    """Seconds that background tasks or wake-ups still due keep an idle
    session counted as alive with no activity at all: the setting
    conductor_background_grace_minutes (45 by default), or, for tests,
    SQUAD_CONDUCTOR_PENDING_GRACE in seconds. Past it the session is woken
    as any idle one is: an agent that stopped without reporting back must
    not hold the wake for ever."""
    raw = config.get('conductor_pending_grace')
    if raw not in (None, ''):
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    minutes = setting_int(config, 'conductor_background_grace_minutes', DEFAULT_BACKGROUND_GRACE_MINUTES)
    return float(max(1, minutes) * 60)


def decide(record, wakes, at, steps, grace=DEFAULT_BACKGROUND_GRACE_MINUTES * 60):
    """The backstop's decision over the record and its wake count. Pure.

    Returns (outcome, reason, wake_number); outcome is skip, fire or wake.
    `grace` is background_grace(config).
    """
    scheduled = record.get('scheduled') or {}
    if scheduled.get('at') and not isinstance(scheduled['at'], (int, float)) or \
            isinstance(scheduled.get('at'), (int, float)) and scheduled['at'] > at + RESET_AHEAD + 86400:
        # A pending wake further ahead than any reset can be is not one this
        # code made; it must not silence the backstop.
        scheduled = {}
    if scheduled.get('at'):
        late = at - scheduled['at']
        grace = 300 if scheduled.get('unit') else 0
        if late < grace:
            return 'skip', 'session alive: scheduled wake at %s, source %s, is pending' % (
                stamp(scheduled['at']), scheduled.get('source')), 0
        return 'fire', 'the scheduled wake at %s has not fired' % stamp(scheduled['at']), 0
    limit = record.get('limit') or {}
    if reset_ahead(limit, at):
        return 'skip', 'session alive: usage limit (%s) until %s; no wake before the reset' % (
            limit.get('kind'), stamp(limit['reset_at'])), 0
    busy = busy_reason(record, at)
    if busy:
        return 'skip', 'session alive: %s' % busy, 0
    quiet_since = max(record.get('last_stop_at') or 0, record.get('last_activity_at') or 0,
                      record.get('started_at') or 0)
    quiet = at - quiet_since
    pending = (record.get('pending_background') or 0) + (record.get('pending_crons') or 0)
    if pending and quiet < grace:
        return 'skip', ('session alive: idle %s with %d background task(s) or scheduled wake-up(s) '
                        'still due to report back; they count for up to %s without any activity '
                        '(conductor_background_grace_minutes)' % (duration(quiet), pending, duration(grace))), 0
    overdue = ''
    if pending:
        overdue = ('; %d background task(s) or wake-up(s) still due, but nothing has happened for longer '
                   'than the %s limit' % (pending, duration(grace)))
    cap = len(steps)
    count = wakes.get('count', 0)
    if count >= cap:
        return 'skip', ('wake cap reached: %d of %d wakes sent since %s and the session has not '
                        'answered; a prompt from anyone else resets it' % (count, cap, stamp(wakes.get('first_at')))), 0
    waited = at - max(quiet_since, wakes.get('last_at') or 0)
    due = steps[count] * 60
    if waited < due:
        return 'skip', 'session alive: idle %s; wake %d of %d is due after %s' % (
            duration(quiet), count + 1, cap, duration(due)), 0
    return 'wake', 'idle %s%s' % (duration(quiet), overdue), count + 1


def tick(args):
    """One backstop check, then the refusal count and, once, the alert."""
    config = load_settings()
    at = now()
    outcome, reason, refused, record = tick_once(config, args, at)
    if args.dry_run:
        return outcome, reason
    note = count_refusal(config, record, args.tab, reason, at) if refused else clear_refusals(config)
    return outcome, reason + note if note else reason


def tick_once(config, args, at):
    """Returns (outcome, reason, refused, record). `refused` is True when a
    wake was due and the pane refused it (the screen was not the idle
    layout, or the paste could not be submitted)."""
    session, tab = args.session, args.tab
    checked = preflight(config, session, tab, at, args.alive_for)
    if len(checked) == 2:
        return checked[0], checked[1], False, None
    record, text, steps = checked
    wakes = current_wakes(config, record)
    outcome, reason, number = decide(record, wakes, at, steps, background_grace(config))
    if outcome == 'skip':
        return outcome, reason, False, record
    if outcome == 'fire':
        fired, why = fire(config, record['session_id'], args.dry_run, at)
        return fired, '%s (%s)' % (why, reason), False, record
    summary = 'wake %d of %d: %s' % (number, len(steps), reason)
    outcome, reason, typed = deliver(config, session, tab, record, text, args.dry_run, summary)
    if typed:
        # A paste whose Enter was withheld counts towards the cap too, so a
        # screen that keeps changing cannot draw an endless series of pastes.
        write_json(wakes_path(config), {'session_id': record.get('session_id'), 'count': number, 'last_at': at,
                                        'first_at': wakes.get('first_at') or at})
    refused = outcome == 'busy' or (outcome == 'failed' and typed is not True)
    return ('skip' if outcome == 'busy' else outcome), reason, refused, record


# --- the alert ------------------------------------------------------------------

# More than this many refused wakes in a row, and the owner is told, once.
ALERT_AFTER = 2
# The alert command runs inside the check, so it may hold the check this long
# at most; then its whole process group is stopped and the log says so.
ALERT_TIMEOUT = 30


def alert_timeout():
    return max(0.1, min(float(ALERT_TIMEOUT), env_seconds('SQUAD_CONDUCTOR_ALERT_TIMEOUT', ALERT_TIMEOUT)))


def refusals_path(config):
    return scratch_root(config) / 'conductor.refusals'


def clear_refusals(config):
    """A check that refused nothing ends the run of refusals; the next run
    may alert again."""
    try:
        refusals_path(config).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass
    return ''


def count_refusal(config, record, tab, reason, at):
    """Count one refused wake. On the first refusal past ALERT_AFTER in a
    row, alert the owner once; never again until a check refuses nothing.
    Returns a note for the log line, or ''."""
    path = refusals_path(config)
    with Locked(path):
        run = read_json(path, {}) or {}
        if run.get('session_id') != (record or {}).get('session_id'):
            run = {'session_id': (record or {}).get('session_id'), 'count': 0, 'first_at': at}
        run['count'] = run.get('count', 0) + 1
        run['last_at'] = at
        due = run['count'] > ALERT_AFTER and not run.get('alerted_at')
        if due:
            run['alerted_at'] = at
        write_json(path, run)
    if not due:
        if run.get('alerted_at'):
            return '; refused %d times in a row, the owner was alerted at %s' % (run['count'], stamp(run['alerted_at']))
        return '; refused %d time(s) in a row' % run['count']
    why = reason.split(', but not typing: ', 1)[-1]
    text = ('Squad conductor: the session in tab %s has work In progress and has been idle, but the wake could not '
            'be typed at %d checks in a row since %s. Reason: %s. Look at the session.'
            % (tab, run['count'], stamp(run['first_at']), why))
    return '; refused %d times in a row: %s' % (run['count'], send_alert(config, text))


def send_alert(config, text):
    """Run conductor_alert_command with the alert text as its last argument.
    No shell: the setting is split into words. Returns what happened, for
    the log line."""
    command = str(config.get('conductor_alert_command') or '').strip()
    if not command:
        return 'owner NOT alerted, because conductor_alert_command is not set: %s' % text
    try:
        argv = shlex.split(command)
    except ValueError:
        return 'owner NOT alerted, because conductor_alert_command cannot be read: %s' % text
    limit = alert_timeout()
    try:
        # Its own process group, so that on expiry a child that keeps the
        # output open (a background session, say) is stopped with it.
        process = subprocess.Popen(argv + [text], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   stdin=subprocess.DEVNULL, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as error:
        return 'owner NOT alerted, the alert command could not run (%s): %s' % (error, text)
    try:
        stdout, stderr = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        for sig in (15, 9):
            try:
                os.killpg(process.pid, sig)
            except OSError:
                pass
        try:
            process.communicate(timeout=1)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass
        return 'owner NOT alerted, the alert command did not finish within %g seconds and was stopped: %s' % (
            limit, text)
    said = ' '.join((stdout or stderr or '').split())[:300]
    if process.returncode != 0:
        return 'owner NOT alerted, the alert command failed (exit %d%s): %s' % (
            process.returncode, ': ' + said if said else '', text)
    return 'owner alerted once%s: %s' % (' (' + said + ')' if said else '', text)


def with_note(config, reason):
    note = message_note(config)
    return '%s; %s' % (reason, note) if note else reason


def cmd_tick(args):
    outcome, reason = tick(args)
    reason = with_note(load_settings(), reason)
    print('%s\t%s' % (outcome, reason.replace('\n', ' ').replace('\t', ' ')))
    return 0


def cmd_fire(args):
    config = load_settings()
    outcome, reason = fire(config, args.session_id, args.dry_run)
    if outcome == 'busy':
        outcome = 'skip'
    reason = with_note(config, reason)
    print('%s\t%s' % (outcome, reason.replace('\n', ' ').replace('\t', ' ')))
    return 0


def cmd_screen(_args):
    state, detail = classify_screen(sys.stdin.read())
    print('%s\t%s' % (state, detail))
    return 0 if state == 'idle' else 1


def cmd_parse(args):
    notice = parse_notice(sys.stdin.read(), float(args.reference) if args.reference else now())
    print(json.dumps(notice))
    return 0 if notice and notice.get('reset_at') else 1


def cmd_message(_args):
    config = load_settings()
    text, problem = wake_message(config)
    if text is None:
        print(problem, file=sys.stderr)
        return 1
    if message_note(config):
        print(message_note(config), file=sys.stderr)
    print(text)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('hook').set_defaults(run=cmd_hook)
    tick_parser = sub.add_parser('tick')
    tick_parser.add_argument('--session', required=True)
    tick_parser.add_argument('--tab', required=True)
    tick_parser.add_argument('--dry-run', action='store_true')
    tick_parser.add_argument('--alive-for', type=int)
    tick_parser.set_defaults(run=cmd_tick)
    fire_parser = sub.add_parser('fire')
    fire_parser.add_argument('session_id')
    fire_parser.add_argument('--dry-run', action='store_true')
    fire_parser.set_defaults(run=cmd_fire)
    hold_parser = sub.add_parser('hold')
    hold_parser.add_argument('reason', nargs='*')
    hold_parser.add_argument('--until')
    hold_parser.set_defaults(run=cmd_hold)
    sub.add_parser('release').set_defaults(run=cmd_release)
    sub.add_parser('hold-status').set_defaults(run=cmd_hold_status)
    sub.add_parser('screen').set_defaults(run=cmd_screen)
    parse_parser = sub.add_parser('parse-notice')
    parse_parser.add_argument('--reference')
    parse_parser.set_defaults(run=cmd_parse)
    sub.add_parser('message').set_defaults(run=cmd_message)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == '__main__':
    sys.exit(main())
