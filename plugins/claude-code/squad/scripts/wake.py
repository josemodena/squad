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
is read only to count the items whose Status is In progress, and the
transcript only for a reset time.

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
  SQUAD_CONDUCTOR_PENDING_GRACE  seconds background tasks are waited for (7200)
  SQUAD_USAGE_FILE               the status-line usage reading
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
MAX_MESSAGE = 1200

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


def sessions_dir(config):
    return scratch_root(config) / 'conductor-sessions'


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
    """The text to type, or (None, why) when the setting is unusable."""
    custom = str(config.get('conductor_wake_message', '')).strip()
    text = MARKER + ' ' + (custom or DEFAULT_MESSAGE)
    if len(text) > MAX_MESSAGE:
        return None, 'the wake message in the settings is longer than %d characters' % MAX_MESSAGE
    if not SAFE_TEXT.fullmatch(text):
        return None, ('the wake message in the settings holds a character outside plain prose '
                      '(letters, digits, spaces and . , : \' " ( ) ? ! / _ -)')
    return text, ''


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


def log(config, outcome, reason):
    """One line in the conductor's log, in its format."""
    try:
        path = log_path(config)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = '%s  %-7s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime()), outcome,
                                  reason.replace('\n', ' '))
        with open(path, 'a') as handle:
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
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name('.' + path.name + '.%d.tmp' % os.getpid())
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + '\n')
    os.replace(tmp, path)


class Locked:
    def __init__(self, path):
        self.path = Path(str(path) + '.lock')

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, 'a')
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


def strings_in(value, depth=0):
    if depth > 6:
        return
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings_in(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from strings_in(item, depth + 1)


def limits_in_transcript(path, since, at):
    """Usage limits recorded in a transcript after `since`.

    Two kinds of record: the harness's own API-error entry, which carries a
    structured reset time (apiErrorParams.rate_limit_info.resetsAt, or
    quotaLimits.resetsAt), and any text that quotes a limit notice, such as
    the notice of an agent that was cut off by the limit.
    """
    found = []
    for entry in transcript_tail(path):
        when = record_time(entry)
        if when is None or when <= since or when > at + 60:
            continue
        info = ((entry.get('apiErrorParams') or {}).get('rate_limit_info')
                or entry.get('quotaLimits') or {}) if isinstance(entry, dict) else {}
        reset = info.get('resetsAt') if isinstance(info, dict) else None
        if isinstance(reset, (int, float)) and reset > 0:
            found.append({'kind': info.get('rateLimitType') or 'unknown', 'reset_at': float(reset),
                          'source': 'transcript (structured reset time)'})
            continue
        for text in strings_in(entry.get('message') or entry.get('content') or ''):
            if 'hit your' not in text:
                continue
            notice = parse_notice(text, when)
            if notice:
                notice['source'] = 'transcript (limit notice text)'
                found.append(notice)
                break
    return found


def usage_reading(config, kind):
    """The status-line usage reading's reset time for a window at its limit.

    The file is the one the quota command reads (the status line's
    rate_limits fields). A window counts only when it is used up, or when it
    is the kind of limit that was hit.
    """
    path = os.path.expanduser(config.get('usage_file') or '~/.cache/claude-code/usage.json')
    data = read_json(path, {}) or {}
    best = None
    for window in ('five_hour', 'seven_day'):
        meter = data.get(window) or {}
        reset = meter.get('resets_at')
        used = meter.get('used_percentage') or 0
        if not isinstance(reset, (int, float)):
            continue
        if used >= 100 or kind == window:
            if best is None or reset > best:
                best = float(reset)
    return best


def find_limit(config, event, record, at):
    """A usage limit that ended this turn or an agent of it, or None.

    The sources, in order of preference: the hook's own input, the
    transcript, the status-line usage reading. The first with a reset time
    wins; a limit with no readable reset time is still returned, so the tick
    knows the reset could not be read.
    """
    name = event.get('hook_event_name', '')
    candidates = []
    if name == 'StopFailure':
        for text in (event.get('error_details'), event.get('last_assistant_message')):
            notice = parse_notice(str(text or ''), at)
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
    hit = name == 'StopFailure' and str(event.get('error')) == 'rate_limit'
    timed = [c for c in candidates if c.get('reset_at') and c['reset_at'] > at]
    if timed:
        best = max(timed, key=lambda c: c['reset_at'])
        return best
    if candidates or hit:
        kind = next((c['kind'] for c in candidates if c.get('kind')), 'unknown')
        reset = usage_reading(config, kind)
        if reset and reset > at:
            return {'kind': kind, 'reset_at': reset, 'source': 'status-line usage reading'}
        return {'kind': kind, 'reset_at': None, 'source': 'none: the reset time could not be read'}
    return None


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


def margin_seconds(config):
    return 60 * setting_int(config, 'conductor_wake_after_reset_minutes', 2)


def handle_limit(config, record, limit, at):
    """Record a limit and schedule its one wake. Returns the log line, or None."""
    record['limit'] = {'kind': limit.get('kind'), 'reset_at': limit.get('reset_at'),
                       'source': limit.get('source'), 'seen_at': at}
    if record.get('zellij_session') != conductor_session(config):
        return None
    if not limit.get('reset_at'):
        return ('skip', 'usage limit (%s) seen, but the reset time could not be read; the ten-minute '
                'tick wakes the session with its backoff' % limit.get('kind'))
    if hold_in_force(config, at):
        return ('skip', 'usage limit (%s) until %s, but a hold is in force: no wake is scheduled' % (
            limit.get('kind'), stamp(limit['reset_at'])))
    if not wake_enabled(config):
        return None
    repeats = setting_int(config, 'conductor_wake_limit_repeats', 3)
    if record.get('limit_wakes', 0) >= repeats:
        record['scheduled'] = None
        return ('skip', 'usage limit (%s) until %s again after %d scheduled wakes: the repeat cap is '
                'reached; the ten-minute tick takes over' % (limit.get('kind'), stamp(limit['reset_at']), repeats))
    fire_at = limit['reset_at'] + margin_seconds(config)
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
    """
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
        if comm == 'claude':
            return pid, fields[19]
        pid = int(fields[1])
    return None, None


def process_alive(pid, started):
    if not pid:
        return True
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
        elif kind.startswith('quota_auto_resume'):
            record['harness_resume'] = {'kind': kind, 'at': at}
    return record


def turn_boundary(config, record, event, at):
    """At the end of a turn or of an agent: look for a usage limit."""
    name = event.get('hook_event_name', '')
    if name not in ('Stop', 'StopFailure', 'SubagentStop'):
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
    conductor.hold"): it is in force until somebody removes it.
    """
    path = hold_path(config)
    if not path.exists():
        return None
    try:
        text = path.read_text()
    except OSError:
        return {'reason': 'the hold file exists but cannot be read', 'until': None}
    try:
        hold = json.loads(text) if text.strip() else None
    except ValueError:
        hold = None
    if not isinstance(hold, dict):
        return {'reason': text.strip().splitlines()[0][:200] if text.strip() else
                'set by hand, no reason given', 'until': None}
    until = hold.get('until')
    if until and at >= float(until):
        if tidy:
            path.unlink(missing_ok=True)
        return None
    hold.setdefault('reason', 'no reason given')
    return hold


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
    print('The conductor neither starts, schedules nor wakes a session while it is in force. '
          'Release it with squad.sh release.')
    return 0


def cmd_release(_args):
    config = load_settings()
    path = hold_path(config)
    if not path.exists():
        print('No hold is in force.')
        return 0
    path.unlink()
    print('Hold released. The conductor may start or wake a session again.')
    return 0


def cmd_hold_status(_args):
    """One line for squad.sh settings; exit 0 when a hold is in force."""
    config = load_settings()
    hold = hold_in_force(config, now(), tidy=False)
    if hold:
        print(describe_hold(hold))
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


def classify_screen(dump):
    """What the harness's pane shows: idle, typed, busy, limit, dialog or unknown.

    Returns (state, detail). Only "idle" lets a wake be typed. The checks read
    Claude Code's terminal interface, which is not a documented contract, so
    anything not recognised stops the wake.
    """
    lines = dump.replace('\r', '').split('\n')
    plain = [visible(line)[0] for line in lines]
    while plain and not plain[-1].strip():
        plain.pop()
    if not plain:
        return 'unknown', 'the pane is blank'
    tail = '\n'.join(plain[-40:])
    if 'esc to interrupt' in tail.lower():
        return 'busy', 'the pane shows a turn running (esc to interrupt)'
    if re.search(r'Usage limit reached|Continuing automatically at|Continuing shortly', tail):
        return 'limit', 'the pane shows the harness waiting for a usage limit to reset'
    # The input box: a rule, a line that starts with the prompt sign, any
    # continuation lines, then another rule. The last such box is the live one.
    box = None
    for index in range(len(plain) - 1, 0, -1):
        if plain[index].lstrip().startswith('❯') and is_rule(plain[index - 1]):
            end = next((j for j in range(index + 1, min(len(plain), index + 30)) if is_rule(plain[j])), None)
            if end is not None:
                box = (index, end)
                break
    if box is None:
        return 'dialog', 'no empty input prompt is visible: a dialog, a menu or another program may be in front'
    if any(re.match(r'\s*❯?\s*\d+\.\s', plain[j]) for j in range(box[0], box[1])):
        return 'dialog', 'the prompt area shows numbered choices: a dialog is open'
    typed = ''
    for j in range(box[0], box[1]):
        text, dims = visible(lines[j])
        start = text.find('❯') + 1 if j == box[0] else 0
        typed += ''.join(char for char, dim in zip(text[start:], dims[start:]) if not dim)
    if typed.strip():
        return 'typed', 'the input prompt already holds typed text'
    return 'idle', 'an empty input prompt'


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


def screen(session, pane):
    out = zellij(session, 'dump-screen', '--ansi', '--pane-id', 'terminal_%s' % pane)
    if out.returncode != 0:
        return 'unknown', 'the pane could not be read'
    return classify_screen(out.stdout)


def type_into(session, pane, text):
    pane_id = 'terminal_%s' % pane
    if zellij(session, 'paste', '--pane-id', pane_id, text).returncode != 0:
        raise RuntimeError('zellij could not paste into %s' % pane_id)
    time.sleep(env_seconds('SQUAD_CONDUCTOR_TYPE_PAUSE', 0.5))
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
    if newest.get('ended_at'):
        return None, 'the newest activity record for the pane is of a session that ended at %s' % stamp(newest['ended_at'])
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
    """Read the board and the pane, then type. Returns (outcome, reason, typed)."""
    script_dir = Path(__file__).resolve().parent
    try:
        in_progress = count_in_progress(board_items(script_dir), config.get('status_field') or 'Status')
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
        return 'skip', '%s, but the board could not be read' % summary, False
    if in_progress == 0:
        return 'skip', '%s, but nothing is In progress on the board' % summary, False
    summary = '%s with %d In progress' % (summary, in_progress)
    pane = str(record.get('zellij_pane'))
    state, detail = screen(session, pane)
    if state != 'idle':
        return 'busy', '%s, but not typing: %s' % (summary, detail), False
    if dry_run:
        return 'dry-run', 'would type the resume message into pane %s of tab %r: %s' % (pane, tab, summary), False
    try:
        type_into(session, pane, text)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        return 'failed', '%s; %s' % (summary, error), False
    time.sleep(env_seconds('SQUAD_CONDUCTOR_VERIFY_PAUSE', 2))
    after, _ = screen(session, pane)
    if after == 'typed':
        return 'wake', '%s; typed into pane %s of tab %r, but the prompt still holds it' % (summary, pane, tab), True
    return 'wake', '%s; resume message typed into pane %s of tab %r' % (summary, pane, tab), True


def preflight(config, session, tab, at, alive_for=None):
    """The checks every wake shares. Returns (record, text, steps) or a skip."""
    alive = 'a tab named %r is open in session %r' % (tab, session)
    if alive_for is not None:
        alive += ', seen alive for %ss' % alive_for
    hold = hold_in_force(config, at)
    if hold:
        return ('skip', 'hold: %s' % describe_hold(hold))
    if not wake_enabled(config):
        return ('skip', 'session alive: %s; waking is off in the settings' % alive)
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
    session, tab = conductor_session(config), conductor_tab(config)
    checked = preflight(config, session, tab, at)
    if len(checked) == 2:
        return checked
    record, text, _steps = checked
    if record.get('session_id') != session_id:
        return 'skip', ('scheduled wake for a session that is no longer the one in tab %r; the tick '
                        'looks after the session there' % tab)
    path = record_path(config, record)
    scheduled = record.get('scheduled') or {}
    limit = record.get('limit') or {}
    if limit.get('reset_at') and limit['reset_at'] > at:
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
        if typed:
            record['scheduled'] = None
            record['limit_wakes'] = record.get('limit_wakes', 0) + 1
        elif outcome == 'busy' and not dry_run:
            defers = (record.get('scheduled') or {}).get('defers', 0) + 1
            if defers > MAX_DEFERS:
                record['scheduled'] = None
                outcome, reason = 'skip', '%s; given up after %d deferrals, the tick takes over' % (reason, MAX_DEFERS)
            else:
                again = at + DEFER_SECONDS
                unit = schedule(config, record, again, scheduled.get('source') or 'deferral')
                record['scheduled'] = dict(scheduled, at=again, unit=unit, defers=defers)
                outcome, reason = 'skip', '%s; deferred to %s (%d of %d)' % (reason, stamp(again), defers, MAX_DEFERS)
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


def decide(record, wakes, at, steps):
    """The backstop's decision over the record and its wake count. Pure.

    Returns (outcome, reason, wake_number); outcome is skip, fire or wake.
    """
    scheduled = record.get('scheduled') or {}
    if scheduled.get('at'):
        late = at - scheduled['at']
        grace = 300 if scheduled.get('unit') else 0
        if late < grace:
            return 'skip', 'session alive: scheduled wake at %s, source %s, is pending' % (
                stamp(scheduled['at']), scheduled.get('source')), 0
        return 'fire', 'the scheduled wake at %s has not fired' % stamp(scheduled['at']), 0
    limit = record.get('limit') or {}
    if limit.get('reset_at') and limit['reset_at'] > at:
        return 'skip', 'session alive: usage limit (%s) until %s; no wake before the reset' % (
            limit.get('kind'), stamp(limit['reset_at'])), 0
    busy = busy_reason(record, at)
    if busy:
        return 'skip', 'session alive: %s' % busy, 0
    quiet_since = max(record.get('last_stop_at') or 0, record.get('last_activity_at') or 0,
                      record.get('started_at') or 0)
    quiet = at - quiet_since
    pending = (record.get('pending_background') or 0) + (record.get('pending_crons') or 0)
    if pending and quiet < env_seconds('SQUAD_CONDUCTOR_PENDING_GRACE', 7200):
        return 'skip', ('session alive: idle %s with %d background task(s) or scheduled wake-up(s) '
                        'still due to report back' % (duration(quiet), pending)), 0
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
    return 'wake', 'idle %s' % duration(quiet), count + 1


def tick(args):
    config = load_settings()
    at = now()
    session, tab = args.session, args.tab
    checked = preflight(config, session, tab, at, args.alive_for)
    if len(checked) == 2:
        return checked
    record, text, steps = checked
    wakes = current_wakes(config, record)
    outcome, reason, number = decide(record, wakes, at, steps)
    if outcome == 'skip':
        return outcome, reason
    if outcome == 'fire':
        fired, why = fire(config, record['session_id'], args.dry_run, at)
        return fired, '%s (%s)' % (why, reason)
    summary = 'wake %d of %d: %s' % (number, len(steps), reason)
    outcome, reason, typed = deliver(config, session, tab, record, text, args.dry_run, summary)
    if typed:
        write_json(wakes_path(config), {'session_id': record.get('session_id'), 'count': number, 'last_at': at,
                                        'first_at': wakes.get('first_at') or at})
    return ('skip' if outcome == 'busy' else outcome), reason


def cmd_tick(args):
    outcome, reason = tick(args)
    print('%s\t%s' % (outcome, reason.replace('\n', ' ').replace('\t', ' ')))
    return 0


def cmd_fire(args):
    outcome, reason = fire(load_settings(), args.session_id, args.dry_run)
    if outcome == 'busy':
        outcome = 'skip'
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
    text, problem = wake_message(load_settings())
    if text is None:
        print(problem, file=sys.stderr)
        return 1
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
