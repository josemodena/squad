#!/usr/bin/env python3
"""Open the Project Manager's conversations in named zellij tabs (Claude Code only).

`pm_sessions: two` (the default) opens a work session in `conductor_tab` and a
management session, the one the Decider talks to, in `management_tab`.
`pm_sessions: one` opens the Project Manager alone, as `single`, in
`conductor_tab`. Each role keeps one
record, `<runtime>/pm/<role>.json`; a role is live while the process the record
names runs, whatever its tab is called. See docs/reference/configuration.md.

    pm_sessions.py start [--role management|work|both] [--background] [--repair] [--dry-run] [--topic T]
    pm_sessions.py status --json
    pm_sessions.py _run ROLE LAUNCH_ID [--dir DIR]   (the tab's command; execs claude)
    pm_sessions.py _hook                             (SessionStart; stdin is the hook input)
    pm_sessions.py _prompt | _stop | _end            (UserPromptSubmit, Stop, SessionEnd)
    pm_sessions.py _dirty                            (Stop: warn or quiet for the unsaved-work warning)
"""
import argparse
import calendar
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid

import meeting
import relay
from meeting import call, locked, model_config
from squad_runtime import atomic, read, root, settings
import wake

SCRIPTS = Path(__file__).resolve().parent
PLUGIN = SCRIPTS.parent
SCHEMA = 1
ROLES = ('management', 'work', 'single')
CLAUDE_FLOOR = (2, 1, 236)
ACCEPT = json.dumps({'crossSessionInbound': 'accept'})
# Managed settings rank above every other source, flag settings included.
MANAGED = Path('/etc/claude-code/managed-settings.json')
# The parent session's identity, bridge and messaging channel never reach a launched session.
STRIP = ('CLAUDECODE', 'CLAUDE_CODE_CHILD_SESSION', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_PROJECT_DIR',
         'CLAUDE_CODE_SESSION_ID', 'CLAUDE_CODE_SESSION_ATTENDED', 'CLAUDE_CODE_CHILD_NOTES_DIR', 'CLAUDE_PID')
STRIP_PREFIXES = ('SQUAD_', 'CLAUDE_CODE_MESSAGING_', 'CLAUDE_CODE_BRIDGE_')
# Claude Code's documented switch: false stops it fetching the account's claude.ai connectors.
CONNECTORS = 'ENABLE_CLAUDEAI_MCP_SERVERS'
GREETING = 'Greet the Decider in one ANSWER line and say the work runs in the other tab.'
TRUST_HINT = ("First run in a folder: Claude Code asks whether you trust it. "
              "Choose 'Yes, I trust this folder' (the default answer is No).")
REPAIR = 'Inspect it, then run squad start --repair.'


# --- settings and names -------------------------------------------------------


def project_of(config):
    return str(Path(config.get('project_dir') or os.getcwd()).expanduser().resolve())


def pm_dir(config):
    return root(config) / 'pm'


def mode(config):
    value = str(config.get('pm_sessions') or 'two').strip().lower()
    if value not in ('one', 'two'):
        raise ValueError('pm_sessions must be one or two, not ' + value)
    return value


def switch(config, key):
    """pm_remote_control and pm_push: True for on (the default), False for off."""
    value = str(config.get(key) or 'on').strip().lower()
    if value not in ('on', 'off'):
        raise ValueError('%s must be on or off, not %s' % (key, value))
    return value == 'on'


def connectors(config):
    """pm_connectors: on (the default), work-off (the work or single session starts without the
    account's claude.ai connectors) or off (every launched session does)."""
    value = str(config.get('pm_connectors') or 'on').strip().lower()
    if value not in ('on', 'work-off', 'off'):
        raise ValueError('pm_connectors must be on, work-off or off, not %s' % value)
    return value


def connectors_on(value, role):
    return value == 'on' or (value == 'work-off' and role == 'management')


def names(config):
    project = project_of(config)
    slug = re.sub(r'[^A-Za-z0-9_-]', '-', Path(project).name)[:30]
    hash4 = hashlib.sha256(project.encode()).hexdigest()[:4]
    return {'management': config.get('management_name') or '%s-%s-board' % (slug, hash4),
            'work': config.get('work_name') or '%s-%s-work' % (slug, hash4)}


def tab_for(config, role):
    return (config.get('management_tab') or 'board') if role == 'management' else wake.conductor_tab(config)


def in_file(config, key):
    """A key the settings file itself sets: start.sh exports every default too."""
    try:
        lines = Path(config.get('settings_file') or '').read_text().splitlines()
    except OSError:
        return None
    for line in lines[1:] if lines and lines[0].rstrip() == '---' else []:
        if line.rstrip() in ('---', '...'):
            break
        name, sep, value = line.partition(':')
        if sep and name == key:
            return value.strip().strip('"\'') or None
    return None


def choose_session(config):
    explicit = in_file(config, 'conductor_session') or config.get('meeting_zellij_session')
    if explicit:
        return explicit
    if os.environ.get('ZELLIJ') is not None and os.environ.get('ZELLIJ_SESSION_NAME'):
        return os.environ['ZELLIJ_SESSION_NAME']
    return wake.conductor_session({})


def trusted(project):
    try:
        known = json.loads((Path.home() / '.claude.json').read_text()).get('projects') or {}
    except (OSError, ValueError, AttributeError):
        return False
    path = Path(project)
    return any((known.get(str(p)) or {}).get('hasTrustDialogAccepted') is True for p in (path, *path.parents))


def user_settings():
    """The user's own Claude Code settings file, in CLAUDE_CONFIG_DIR when that is set."""
    return Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'settings.json'


def bypass_accepted():
    try:
        data = json.loads(user_settings().read_text())
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get('skipDangerousModePermissionPrompt') is True


def default_mode(path):
    """permissions.defaultMode in this settings file, or None."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    mode = isinstance(data, dict) and isinstance(data.get('permissions'), dict) and data['permissions'].get('defaultMode')
    return mode if isinstance(mode, str) and mode else None


def user_default_mode():
    """permissions.defaultMode in the user's own settings, or None."""
    return default_mode(user_settings())


def mode_elsewhere(project):
    """(mode, file) for the first settings source above the user's that names a default mode for a
    session started in project (managed, then local, then project settings), or None."""
    for path in (MANAGED, Path(project) / '.claude/settings.local.json', Path(project) / '.claude/settings.json'):
        mode = default_mode(path)
        if mode:
            return mode, path
    return None


def launch_mode(config, role, project):
    """(mode, text): the mode the launcher names for this session (None: it names none), and the mode the
    session starts in with where it comes from, as squad status shows it.

    The work and single sessions get the user's own default only when nothing else names a mode:
    a managed, project or local mode ranks above the user's and is left to Claude Code, so a project
    that chose a narrower mode never gets the user's wider one."""
    if role == 'management':
        mode = config.get('management_permission_mode')
        return (mode, mode + ' from management_permission_mode') if mode else (
            'default', "default, the launcher's default for management")
    mode = config.get('work_permission_mode')
    if mode:
        return mode, mode + ' from work_permission_mode'
    found = mode_elsewhere(project)
    if found:
        return None, '%s from %s' % found
    mode = user_default_mode()
    return (mode, mode + ' from your own Claude Code settings') if mode else (
        None, "not named, Claude Code's own default")


def started(pid):
    stat = Path('/proc/%d/stat' % pid).read_text()
    return stat[stat.rfind(')') + 2:].split()[19]


def live(record):
    return isinstance(record, dict) and wake.process_alive(record.get('pid'), record.get('pid_started'))


def load(directory, role):
    try:
        record = read(directory / (role + '.json'))
    except (OSError, ValueError):
        return 'unreadable'
    if record is not None and (not isinstance(record, dict) or record.get('schema') != SCHEMA):
        return 'unreadable'
    return record


def resumable(record):
    """A session id worth resuming: its hook ran, or Claude Code wrote its transcript."""
    sid = isinstance(record, dict) and record.get('session_id')
    if not sid:
        return None
    if record.get('hook_seen_at') or any((Path.home() / '.claude/projects').glob('*/%s.jsonl' % sid)):
        return sid
    return None


# --- what each role runs ------------------------------------------------------


def work_prompt(config, topic):
    from coordinator import prompt
    return (prompt(config, topic) + ' Read %s. Use scripts from %s.'
            % (PLUGIN / 'skills/project-manager/SKILL.md', SCRIPTS))


def forced_off(record):
    """What the flag settings turn off for this session: they beat the user's own settings, so a
    Remote Control at startup or push the user turned on for every session stays off here too."""
    out = {}
    if record.get('pm_remote_control') == 'off':
        out['remoteControlAtStartup'] = False
    if record.get('pm_push') == 'off':
        out['agentPushNotifEnabled'] = False
    # The first layer: true in any settings source wins, so a settings file's env block that names
    # ENABLE_CLAUDEAI_MCP_SERVERS cannot turn the connectors back on. The variable is the second layer.
    if record.get('connectors') is False:
        out['disableClaudeAiConnectors'] = True
    return out


def management_settings(directory, record=None):
    record = record or {}
    push = record.get('push', True)
    data = {'crossSessionInbound': 'accept', 'agentPushNotifEnabled': push, 'permissions': {'allow': [
        # The board is read in its one exact form: a prefix would also allow
        # `board restore` and `board snapshot`, which change state.
        'Read(/%s/**)' % directory, 'Bash(bash %s/squad.sh board)' % SCRIPTS,
        'Bash(bash %s/squad.sh relay *)' % SCRIPTS, 'Bash(squad relay *)', 'Bash(squad board)',
        'Bash(squad alert *)', 'Bash(gh issue view *)'] + (['PushNotification'] if push else []) +
        ['SendMessage', 'ListAgents', 'ToolSearch']}}
    data.update(forced_off(record))
    if record.get('permission_mode'):
        data['permissions']['defaultMode'] = record['permission_mode']
    return data


def pinned_mode(record):
    """The session's mode named in its flag settings. Claude Code offers once, over the session's
    first screen, to make auto mode the user's default when the user's settings name another default
    mode and no other settings source names one; a mode named here never raises that offer, and the
    user's own settings are left as they are. That condition was read from Claude Code 2.1.337's
    behaviour and is not documented: recheck it after a Claude Code upgrade."""
    mode = record.get('permission_mode')
    return {'permissions': {'defaultMode': mode}} if mode else {}


def render(config, role, directory, own):
    peer = own['work' if role == 'management' else 'management']
    values = {'decider': config.get('decider') or 'the Decider', 'self': own[role], 'peer': peer,
              'runtime': str(directory), 'briefing': str(directory / 'briefing.md'),
              'relay': str(directory / 'relay.jsonl'), 'meeting_open': str(directory / 'meeting-open'),
              'scripts': str(SCRIPTS)}
    text = (PLUGIN / 'docs/roles' / ('pm-%s.md' % role)).read_text()
    return re.sub(r'\{\{(\w+)\}\}', lambda m: values[m[1]], text)


def new_record(config, role, session, resume_id, topic):
    directory, own = pm_dir(config), names(config)
    model, effort = model_config(config, 'claude-code')
    two = role != 'single'
    remote, push = switch(config, 'pm_remote_control'), switch(config, 'pm_push')
    reach = connectors(config)
    mode, came_from = launch_mode(config, role, project_of(config))
    record = {'schema': SCHEMA, 'role': role, 'launch_id': uuid.uuid4().hex,
              'session_id': resume_id or str(uuid.uuid4()), 'resume': bool(resume_id),
              'name': own['management' if role == 'management' else 'work'],
              'peer': own['work' if role == 'management' else 'management'] if two else None,
              'tab': tab_for(config, role), 'tab_id': None, 'zellij_session': session,
              'project': project_of(config), 'squad_settings': str(Path(config['settings_file']).resolve()),
              'runtime_dir': str(root(config)), 'pid': None, 'pid_started': None, 'status': 'launching',
              'reason': '', 'started_at': time.time(), 'hook_seen_at': None, 'messaging_socket': None,
              'model': model, 'effort': effort,
              'permission_mode': mode, 'permission_mode_from': came_from,
              'remote_control': role == 'management' and remote, 'push': role == 'management' and push,
              'pm_remote_control': 'on' if remote else 'off', 'pm_push': 'on' if push else 'off',
              'pm_connectors': reach, 'connectors': connectors_on(reach, role),
              'settings_file': None,
              'role_file': str(directory / (role + '.md')) if two else None,
              'wait_for': str(directory / 'management.json') if role == 'work' else None}
    if role == 'management':
        record['settings_file'] = str(directory / 'management-settings.json')
    record['prompt'] = None if resume_id else GREETING if role == 'management' else work_prompt(config, topic)
    return record


def argv(record):
    args = ['claude', '-n', record['name']]
    args += ['--resume', record['session_id']] if record.get('resume') else ['--session-id', record['session_id']]
    args += ['--model', record['model'], '--effort', record['effort']]
    if record['role'] == 'management':
        args += ['--settings', record['settings_file']]
    elif record['role'] == 'work':
        args += ['--settings', json.dumps(dict(json.loads(ACCEPT), **forced_off(record), **pinned_mode(record)))]
    elif forced_off(record) or pinned_mode(record):
        args += ['--settings', json.dumps(dict(forced_off(record), **pinned_mode(record)))]
    if record.get('permission_mode'):
        args += ['--permission-mode', record['permission_mode']]
    if record.get('remote_control'):
        args += ['--remote-control', record['name']]
    if record.get('role_file'):
        args += ['--append-system-prompt-file', record['role_file']]
    if record.get('prompt') and not record.get('resume'):
        args.append(record['prompt'])
    return args


def environment(record, base):
    env = {k: v for k, v in base.items() if not k.startswith(STRIP_PREFIXES) and k not in STRIP}
    if record.get('connectors') is False:
        env[CONNECTORS] = 'false'
    env.update(SQUAD_PM_ROLE=record['role'], SQUAD_PM_LAUNCH=record['launch_id'],
               SQUAD_SETTINGS=record['squad_settings'], SQUAD_PROJECT_DIR=record['project'],
               SQUAD_RUNTIME_DIR=record['runtime_dir'])
    return env


# --- zellij -------------------------------------------------------------------


NO_SESSIONS = 'No active zellij sessions found.'


def sessions():
    """Each session name, True when it has exited; None when zellij could not list them. With no
    session at all zellij exits 1 and says NO_SESSIONS (0.44.3): that listing worked and is empty."""
    try:
        out = subprocess.run(['zellij', 'list-sessions', '--no-formatting'], text=True, capture_output=True)
    except OSError:
        return None
    if out.returncode:
        said = (out.stderr.strip() or out.stdout.strip()).splitlines()
        return {} if out.returncode == 1 and said == [NO_SESSIONS] else None
    return {line.split()[0]: 'EXITED' in line for line in out.stdout.splitlines() if line.strip()}


def ensure_session(session):
    """running, resurrected, created, or unknown when the first listing failed: only a listing that
    worked and lacked the session proves this run created it."""
    listed = sessions()
    if (listed or {}).get(session) is False:
        return 'running'
    call(['zellij', 'attach', '--create-background', session])
    for _ in range(50):
        if (sessions() or {}).get(session) is False:
            if listed is None:
                return 'unknown'
            return 'resurrected' if session in listed else 'created'
        time.sleep(0.2)
    raise ValueError('zellij session %s could not be started; run zellij attach %s to see why' % (session, session))


def pane_list(session):
    return json.loads(meeting.zellij(session, 'list-panes', '--json', '--tab') or '[]')


def layout(session):
    """Tab names by id, and the tab id of every pane by its client-facing id (terminal_N)."""
    tabs, panes = {}, {}
    for pane in pane_list(session):
        tabs[pane['tab_id']] = pane['tab_name']
        panes['%s_%s' % ('plugin' if pane.get('is_plugin') else 'terminal', pane['id'])] = pane['tab_id']
    return tabs, panes


def settled_layout(session, brought):
    """A resurrected session restores its tabs a moment after it is listed, and a created one draws its
    default tab a moment after: wait until they are there and stop changing."""
    current = layout(session)
    if brought not in ('resurrected', 'created', 'unknown'):
        return current
    same, deadline = 0, time.monotonic() + float(os.environ.get('SQUAD_PM_SETTLE') or 10)
    while (same < 3 or not current[0]) and time.monotonic() < deadline:
        time.sleep(0.5)
        latest = layout(session)
        same = same + 1 if latest == current else 0
        current = latest
    return current


def client_tabs(session, tabs, panes):
    found = []
    for line in meeting.zellij(session, 'list-clients').splitlines()[1:]:
        parts = line.split()
        if len(parts) > 1 and parts[1] in panes and tabs.get(panes[parts[1]]) not in found:
            found.append(tabs[panes[parts[1]]])
    return found


def new_tab_id(session, tabs, name):
    """The id of the tab just opened when new-tab printed none: the one new tab of that name."""
    try:
        latest, _ = layout(session)
    except (ValueError, KeyError):
        return None
    fresh = [t for t, n in latest.items() if n == name and t not in tabs]
    return fresh[0] if len(fresh) == 1 else None


def bare_shell(session, config, directory, ours=()):
    """(tab id, pane id) of zellij's own first tab when it is provably empty, else None.

    The session must hold that one tab beside the tabs in `ours`; the tab one pane, the
    default shell (no command set) and not exited; and no role may claim it, by record or
    by tab name. Any read that fails, or a field that is missing, proves nothing."""
    try:
        listed = pane_list(session)
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(listed, list):
        return None
    others = {}
    for pane in listed:
        if not isinstance(pane, dict) or 'tab_id' not in pane:
            return None
        if pane['tab_id'] not in ours:
            others.setdefault(pane['tab_id'], []).append(pane)
    if len(others) != 1:
        return None
    (tab_id, found), = others.items()
    terminals = [p for p in found if not p.get('is_plugin')]
    if len(terminals) != 1:
        return None
    pane = terminals[0]
    if 'terminal_command' not in pane or pane['terminal_command'] is not None or pane.get('exited') is not False:
        return None
    if pane.get('tab_name') in {tab_for(config, role) for role in ROLES}:
        return None
    for role in ROLES:
        record = load(directory, role)
        if record == 'unreadable' or (isinstance(record, dict) and record.get('tab_id') == tab_id):
            return None
    return tab_id, pane.get('id')


def close_tab(session, tabs, tab_id):
    meeting.zellij(session, 'close-tab-by-id', str(tab_id))
    tabs.pop(tab_id, None)


# --- reconcile ----------------------------------------------------------------


def decide(record, tab, tabs, resurrected=False):
    """(action, why, tabs to close); for ambiguous, None means --repair cannot help.

    A tab is closed without --repair only when it is the role's own: its id is the
    dead record's tab_id, or, right after a resurrection (restored tabs get new
    ids), it is the one tab of the role's name. Any other tab of that name may be
    someone else's conversation.
    """
    named = sorted(t for t, n in tabs.items() if n == tab)
    if record == 'unreadable':
        return 'ambiguous', 'its record cannot be read', named
    own = record.get('tab_id') if isinstance(record, dict) else None
    if live(record):
        if own is None and named:
            return 'ambiguous', 'its tab id was not recorded', []
        if own in named:
            extra = [t for t in named if t != own]
            return ('ambiguous', '%d tabs are named %s' % (len(named), tab), extra) if extra else ('keep', '', [])
        return ('ambiguous', 'its conversation still runs (process %s) but not in tab %s; end it there first'
                % (record['pid'], tab), None)
    if len(named) > 1:
        return 'ambiguous', '%d tabs are named %s' % (len(named), tab), named
    if not named:
        return 'open', '', []
    if record is not None and (own in named or resurrected):
        return 'replace', '', named
    return 'ambiguous', 'tab %s is not the one this role recorded, so it may be another conversation' % tab, named


GUIDE = ("Before you type /exit, read 'Before you type /exit' in docs/guides/migration.md: background agents "
         "and wake-ups end with the conversation.")


def exit_hint(tab, proven=True):
    hint = 'A Project Manager from an earlier version runs in tab %s. Type /exit in tab %s, then run squad start again.' % (tab, tab)
    if not proven:
        hint += (' If it has already ended, close tab %s yourself or run squad start --repair, which closes it '
                 'only when its activity records show it ended.' % tab)
    return hint + ' ' + GUIDE


def not_closed(tab, why):
    """The refusal to close a tab squad start cannot prove is free: it names the tab."""
    return ('squad start did not close tab %s: %s, and it never closes a conversation it did not start. Type /exit '
            'there if a conversation runs, or close tab %s yourself, then run squad start again.' % (tab, why, tab))


# --- activity records: whose conversation a pane holds ----------------------------


def activity(config, session):
    """Every readable activity record the hooks wrote for this zellij session."""
    out = []
    for path in wake.sessions_dir(config).glob('*.json'):
        record = wake.read_json(path)
        if isinstance(record, dict) and record.get('zellij_session') == session:
            out.append(record)
    return out


def ended(found):
    """Proven ended: its SessionEnd ran, or the process it names, by pid and start time, is gone."""
    if found.get('ended_at'):
        return True
    pid, when = found.get('harness_pid'), found.get('harness_started')
    return bool(pid and when) and not wake.process_alive(pid, when)


def parent(pid):
    try:
        stat = Path('/proc/%d/stat' % int(pid)).read_text()
        return int(stat[stat.rfind(')') + 2:].split()[1])
    except (OSError, ValueError, TypeError, IndexError):
        return None


def descends(pid, ancestor):
    """pid is ancestor or a process below it."""
    for _ in range(32):
        if not pid or pid <= 1:
            return False
        if pid == ancestor:
            return True
        pid = parent(pid)
    return False


def ours(found, lives):
    """A conversation of a live role: its session id, or its process is the role's process or a child
    of it (a session id changes inside the same process, with /clear say)."""
    for record in lives:
        if found.get('session_id') and found.get('session_id') == record.get('session_id'):
            return True
        pid = found.get('harness_pid')
        if (pid and wake.process_alive(pid, found.get('harness_started'))
                and descends(int(pid), int(record['pid']))):
            return True
    return False


def tab_panes(tabs, panes, tab_ids):
    return {key.split('_', 1)[1] for key, t in panes.items() if t in tab_ids and key.startswith('terminal_')}


def in_panes(records, ids):
    return [r for r in records if str(r.get('zellij_pane')) in ids]


def stranger(config, session, tabs, panes, role, records, lives):
    """The newest activity record in this role's tab that is not proven ended and is not a live role's
    own: a conversation squad start did not start, whether or not its process is known. Or None."""
    tab = tab_for(config, role)
    ids = tab_panes(tabs, panes, {t for t, n in tabs.items() if n == tab})
    open_ = [r for r in in_panes(records, ids) if not ended(r) and not ours(r, lives)]
    return max(open_, key=lambda r: (r.get('started_at') or r.get('created_at') or 0, r.get('updated_at') or 0),
               default=None)


def inside(path, project):
    try:
        Path(path).resolve().relative_to(project)
        return True
    except (ValueError, OSError):
        return False


def elsewhere(config, tabs, panes, records, holders, lives):
    """Tabs not named for a role that hold a conversation in this project squad start did not start:
    no end, no role, its process alive or unknown, its pane still there, its session id no role
    record holds. A Project Manager there would be a second one on the board."""
    role_tabs = {tab_for(config, role) for role in ('work', 'management')}
    project = project_of(config)
    found = set()
    for record in records:
        tab_id = panes.get('terminal_%s' % record.get('zellij_pane'))
        if (tab_id is None or tabs.get(tab_id) in role_tabs or record.get('role') or ended(record)
                or record.get('session_id') in holders or ours(record, lives)
                or (record.get('cwd') and not inside(record['cwd'], project))):
            continue
        found.add(tabs[tab_id])
    return sorted(found)


def provably_free(config, session, tabs, panes, tab_id, records):
    """Refuses, naming the tab, unless every terminal pane in it has an activity record and every
    record in it is proven ended: what --repair needs before it closes a tab it did not open."""
    ids = tab_panes(tabs, panes, {tab_id})
    held = in_panes(records, ids)
    if any(not ended(r) for r in held):
        raise ValueError(not_closed(tabs[tab_id], 'a conversation in it has not been proven ended'))
    if not ids or {str(r.get('zellij_pane')) for r in held} != ids:
        raise ValueError(not_closed(tabs[tab_id], 'no activity record proves that the conversation in it ended'))


def shell_of(pid):
    """The shell a conversation runs in, from its process: {'shell_pid', 'shell_started'}; shell_pid
    None when the conversation is the pane's own command (nothing else can run there); {} when not known."""
    up = parent(pid) if pid else None
    if not up:
        return {}
    try:
        comm = Path('/proc/%d/comm' % up).read_text().strip()
    except OSError:
        return {}
    if comm.startswith('zellij'):
        return {'shell_pid': None, 'shell_started': None}
    when = pid_started(up)
    return {'shell_pid': up, 'shell_started': when} if when else {}


def shell_busy(adopt):
    """The adopted conversation's shell is alive and runs another program now."""
    pid = adopt.get('shell_pid')
    if not pid or not wake.process_alive(pid, adopt.get('shell_started')):
        return False
    for stat in Path('/proc').glob('[0-9]*/stat'):
        try:
            text = stat.read_text()
        except OSError:
            continue
        fields = text[text.rfind(')') + 2:].split()
        if fields[1] == str(pid) and fields[0] not in ('Z', 'X'):
            return True
    return False


def pid_started(pid):
    try:
        return started(int(pid))
    except (OSError, ValueError, TypeError, IndexError):
        return None


def adopt_state(adopt):
    """running (its process is proved alive), unknown (only --repair may close it) or ended."""
    if adopt.get('source') == 'meeting':
        old = read(adopt['meeting_record'], {}) or {}
        pid, when = old.get('pid'), adopt.get('pid_started')
        if old.get('status') not in ('launching', 'running') or not pid:
            return 'ended'
        now = pid_started(pid)
        # The meeting record has no start time: the one seen at adoption guards a reused pid.
        return 'ended' if now is None or (when is not None and now != when) else 'unknown'
    if not adopt.get('harness_pid'):
        return 'unknown'  # fail closed: nothing ties the tab to a process
    return 'running' if wake.process_alive(adopt['harness_pid'], adopt.get('harness_started')) else 'ended'


def legacy(config, session, directory, record, tabs, panes, records, repair=False):
    """(the adoption to resume or None, tab ids to close once every role is decided); raises the /exit
    refusal while an old PM may still run.

    An old PM is a 0.9.1 squad start meeting tab, or a session started by hand in
    conductor_tab: no role record, or a dead one while the tab's own activity
    record shows a live harness. Only /exit, typed by the Decider, is safe: from
    outside nothing tells whether its turn is running. An adoption not tied to a
    running process by pid and start time is closed only under --repair, and only
    when the tab's activity records prove it ended. An ended adoption's tab is not
    closed while another program runs in its shell, nor, without --repair, when
    that shell is not known.
    """
    path = directory / 'adopt.json'
    try:
        adopt = read(path)
    except ValueError:
        adopt = None
    if isinstance(adopt, dict):
        state = adopt_state(adopt)
        if state == 'running' or (state == 'unknown' and not repair):
            raise ValueError(exit_hint(adopt['tab'], state == 'running'))
        tab_id = adopt.get('tab_id')
        if tab_id is None and adopt.get('zellij_session') == session:
            tab_id = next((t for t, n in tabs.items() if n == adopt['tab']), None)
        if tab_id not in tabs:
            return adopt, []
        hand = adopt.get('source') != 'meeting'
        if hand and shell_busy(adopt):
            raise ValueError(not_closed(tabs[tab_id], 'its conversation has ended, but another program runs there now'))
        if state == 'unknown' or (hand and 'shell_pid' not in adopt):
            if not repair:
                raise ValueError(not_closed(tabs[tab_id], 'its conversation has ended, but what runs there now '
                                            'cannot be told') + ' squad start --repair closes it when its activity '
                                 'records show it ended.')
            provably_free(config, session, tabs, panes, tab_id, records)
        return adopt, [tab_id]
    if record is not None and not isinstance(record, dict):
        return None, []
    old_path = meeting.namespace(config, 'claude-code') / 'pm.json'
    old = (read(old_path, {}) or {}) if record is None else {}
    if old.get('status') in ('launching', 'running') and old.get('tab'):
        old_session = old.get('zellij_session') or session
        try:
            present = old['tab'] in (tabs.values() if old_session == session else
                                     meeting.zellij(old_session, 'query-tab-names').splitlines())
        except ValueError:
            present = False
        if present:
            atomic(path, {'source': 'meeting', 'meeting_record': str(old_path), 'tab': old['tab'], 'tab_id': None,
                          'zellij_session': old_session, 'session_id': old.get('session_id'),
                          'pid_started': pid_started(old.get('pid')), 'at': time.time()})
            raise ValueError(exit_hint(old['tab'], False))
    tab = wake.conductor_tab(config)
    tab_id = next((t for t, n in sorted(tabs.items()) if n == tab), None)
    if tab_id is None:
        return None, []
    if record is not None:
        return None, []  # our own role's tab, or a crashed one: reconcile handles it
    held = in_panes(records, tab_panes(tabs, panes, {tab_id}))
    # Every record here has ended (stranger refused any other): the newest is the one to resume.
    found = max(held, key=lambda r: (r.get('started_at') or r.get('created_at') or 0), default={})
    remember(path, tab, tab_id, session, found)
    raise ValueError(exit_hint(tab, False))


def remember(path, tab, tab_id, session, found):
    """The adoption of a conversation in conductor_tab: once it has ended, squad start resumes it.
    Its shell is kept too, so its tab is not closed while another program runs there."""
    atomic(path, dict({'source': 'tab', 'tab': tab, 'tab_id': tab_id, 'zellij_session': session,
                       'session_id': found.get('session_id'), 'harness_pid': found.get('harness_pid'),
                       'harness_started': found.get('harness_started'), 'at': time.time()},
                      **(shell_of(found['harness_pid']) if wake.process_alive(found.get('harness_pid'),
                                                                               found.get('harness_started')) else {})))


def adopt_found(path, tab, tab_id, session, hit):
    """Adopt the conversation found, unless the adoption already names it or is a 0.9.1 meeting tab
    that has not ended: the switch-over resumes the conversation that holds the recent context."""
    try:
        old = read(path)
    except ValueError:
        old = None
    if isinstance(old, dict) and (old.get('session_id') == hit.get('session_id') or
                                  (old.get('source') == 'meeting' and adopt_state(old) != 'ended')):
        return
    remember(path, tab, tab_id, session, hit)


def strangers_hint(found, others=()):
    """One plain refusal for conversations squad start did not start: found is [(role, tab)] for the
    role tabs, others the tabs of another name."""
    if found:
        where = ' and '.join('tab %s' % tab for _, tab in found)
        text = ('squad start found a Project Manager conversation that it did not start in %s, so it opened nothing: '
                'it never closes or types into a conversation it did not start. Type /exit in %s, then run squad '
                'start again to switch over' % (where, ' and in '.join('tab %s' % tab for _, tab in found)))
        carried = [(role, tab) for role, tab in found if role != 'management']
        if carried:
            role, tab = carried[0]
            text += '; the conversation in tab %s carries on as the %s session' % (
                tab, 'work' if role == 'work' else 'Project Manager')
        board = [tab for role, tab in found if role == 'management']
        if board:
            text += ('; the management session starts new. If tab %s stays open after /exit, close it or run '
                     'squad start --repair' % board[0])
        text += '.'
    if others:
        where = ' and '.join('tab %s' % tab for tab in others)
        text = (text + ' It also found' if found else 'squad start found') + (
            ' a conversation in this project that it did not start in %s%s: a Project Manager opened beside it '
            'would make two conversations working one board. Type /exit in %s, then run squad start again.'
            % (where, '' if found else ', so it opened nothing', where))
    return text + ' ' + GUIDE + ' To keep working as you are, leave them and do not run squad start.'


def release_hold(config):
    path = wake.hold_path(config)
    try:
        hold = json.loads(path.read_text())
    except (OSError, ValueError):
        hold = None
    if isinstance(hold, dict) and hold.get('set_by') == 'squad-stop':
        path.unlink(missing_ok=True)
        return 'Released the conductor hold that squad stop set.'
    current = wake.hold_in_force(config, time.time(), tidy=False)
    if current:
        return ('The conductor hold is still in force: %s. Release it with squad.sh release.'
                % wake.describe_hold(current))
    return ''


def preflight(config):
    if not shutil.which('zellij'):
        raise ValueError('Install zellij: see https://zellij.dev/documentation/installation, then run squad doctor')
    if not shutil.which('claude'):
        raise ValueError('Install Claude Code (claude on PATH), then run squad doctor')
    version = re.search(r'(\d+)\.(\d+)\.(\d+)', call(['claude', '--version']))
    if not version or tuple(map(int, version.groups())) < CLAUDE_FLOOR:
        raise ValueError('Upgrade Claude Code to 2.1.236 or later (claude update), then run squad start again')
    if 'INITIAL_COMMAND' not in call(['zellij', 'action', 'new-tab', '--help']):
        raise ValueError('Upgrade zellij: new-tab must take a command after --')
    if config.get('work_permission_mode') == 'bypassPermissions' and not bypass_accepted():
        raise ValueError('Run `claude --permission-mode bypassPermissions` once in this folder and accept, '
                         'or unset work_permission_mode.')


def plan_roles(config, role):
    if mode(config) == 'one':
        if role == 'management':
            raise ValueError('pm_sessions is one: there is no management session')
        return ['single']
    return [r for r in ('work', 'management') if role in ('both', r)]


def dry_plan(config, roles, session, topic):
    directory = pm_dir(config)
    out = []
    for role in roles:
        old = load(directory, role)
        record = new_record(config, role, session, resumable(old), topic)
        env = environment(record, {})
        out.append({'role': role, 'tab': record['tab'], 'name': record['name'],
                    'action': 'keep' if live(old) else 'open or replace', 'resume': record['resume'],
                    'argv': argv(record), 'env': {'set': env, 'unset': list(STRIP) + [p + '*' for p in STRIP_PREFIXES]}})
    plan = {'action': 'dry-run', 'mode': mode(config), 'zellij_session': session, 'order': roles, 'roles': out}
    if 'management' in roles:
        record = new_record(config, 'management', session, None, topic)
        plan['management_settings'] = management_settings(directory, record)
    return plan


def start(config, role='both', topic='delivery', background=False, repair=False, dry_run=False):
    roles = plan_roles(config, role)
    model_config(config, 'claude-code')
    for key in ('pm_remote_control', 'pm_push'):
        switch(config, key)
    connectors(config)
    session = choose_session(config)
    if dry_run:
        return dry_plan(config, roles, session, topic)
    preflight(config)
    notes = [n for n in [default_notice(config)] if n]
    for note in notes:
        print('NOTE ' + note, file=sys.stderr, flush=True)
    brought = ensure_session(session)
    directory = pm_dir(config)
    result = {'action': 'start', 'mode': mode(config), 'zellij_session': session, 'session': brought,
              'roles': [], 'notes': notes}
    opened = False
    with locked(directory):
        tabs, panes = settled_layout(session, brought)
        before = client_tabs(session, tabs, panes) if background else []
        # A session this run created holds zellij's default shell tab: it goes once ours are open,
        # but only while it is provably that empty shell (see bare_shell).
        empty = bare_shell(session, config, directory) if brought == 'created' else None
        # A conversation squad start did not start is never closed or typed into: name every one, then stop.
        # Any activity record in a role's tab that has not provably ended counts, its process known or not.
        records = activity(config, session)
        loaded = {role: load(directory, role) for role in ROLES}
        lives = [r for r in loaded.values() if live(r)]
        found = []
        for name in roles:
            hit = stranger(config, session, tabs, panes, name, records, lives)
            if hit:
                found.append((name, tab_for(config, name)))
                if name != 'management':
                    adopt_found(directory / 'adopt.json', tab_for(config, name),
                                panes.get('terminal_%s' % hit.get('zellij_pane')), session, hit)
        holders = {r.get('session_id') for r in loaded.values() if isinstance(r, dict) and r.get('session_id')}
        others = elsewhere(config, tabs, panes, records, holders, lives) if mode(config) == 'two' else []
        if found or others:
            raise ValueError(strangers_hint(found, others))
        ours = set()
        decisions = {}
        # Nothing closes until every role is decided: a refusal leaves every tab as it was.
        view, closes, unreadable = dict(tabs), [], []
        for name in roles:
            record = load(directory, name)
            adopt, freed = (legacy(config, session, directory, record, view, panes, records, repair)
                            if name in ('work', 'single') else (None, []))
            for tab_id in freed:
                view.pop(tab_id, None)
            closes += freed
            tab = tab_for(config, name)
            action, why, closable = decide(record, tab, view, brought == 'resurrected')
            if action == 'ambiguous':
                if not repair or closable is None:
                    raise ValueError('The %s session is ambiguous: %s. %s' % (name, why, '' if closable is None else REPAIR))
                # --repair closes a tab it did not open only when its records prove it ended.
                for tab_id in closable:
                    provably_free(config, session, view, panes, tab_id, records)
                for tab_id in closable:
                    view.pop(tab_id, None)
                closes += closable
                if record == 'unreadable':
                    unreadable.append(name)
                    record = None
                if live(record) and record.get('tab_id') is None:
                    named = [t for t, n in view.items() if n == tab]
                    if len(named) != 1:
                        raise ValueError('The %s session runs (process %s) but its tab cannot be told apart; '
                                         'end it first' % (name, record['pid']))
                    record['tab_id'] = named[0]
                    atomic(directory / (name + '.json'), record)
                action = 'keep' if live(record) else 'open'
                closable = []
            decisions[name] = (record, action, adopt, closable)
        for tab_id in closes:
            close_tab(session, tabs, tab_id)
        for name in unreadable:
            os.replace(directory / (name + '.json'), directory / ('%s.unreadable-%d.json' % (name, time.time())))
        for _record, _action, adopt, _closable in decisions.values():
            if adopt and adopt.get('meeting_record'):
                with locked(Path(adopt['meeting_record']).parent):
                    old = read(adopt['meeting_record'], {}) or {}
                    if old and old.get('status') != 'completed':
                        old.update(status='completed', reason='adopted as the work session')
                        atomic(adopt['meeting_record'], old)
        for name in roles:
            record, action, adopt, closable = decisions[name]
            if action == 'keep':
                result['roles'].append({'role': name, 'action': 'kept', 'tab': record['tab'], 'name': record['name']})
                continue
            tab = tab_for(config, name)
            for tab_id in closable:
                close_tab(session, tabs, tab_id)
            resume_id = (adopt or {}).get('session_id') or resumable(record)
            fresh = new_record(config, name, session, resume_id, topic)
            if fresh['role_file']:
                Path(fresh['role_file']).write_text(render(config, name, directory, names(config)))
            if fresh['settings_file']:
                atomic(fresh['settings_file'], management_settings(directory, fresh))
            path = directory / (name + '.json')
            atomic(path, fresh)
            output = meeting.zellij(session, 'new-tab', '--name', tab, '--cwd', fresh['project'], '--close-on-exit',
                                    '--', sys.executable, str(SCRIPTS / 'pm_sessions.py'), '_run', name,
                                    fresh['launch_id'], '--dir', str(directory))
            last = (output.strip().splitlines() or [''])[-1].strip()
            fresh['tab_id'] = int(last) if last.isdigit() else new_tab_id(session, tabs, tab)
            if fresh['tab_id'] is None:
                fresh['reason'] = 'zellij gave no tab id; if this role is refused later, run squad start --repair'
            atomic(path, fresh)
            if fresh['tab_id'] is not None:
                tabs[fresh['tab_id']] = tab
                ours.add(fresh['tab_id'])
            if adopt:
                (directory / 'adopt.json').unlink(missing_ok=True)
            opened = True
            result['roles'].append({'role': name, 'action': 'replaced' if action == 'replace' else 'opened',
                                    'tab': tab, 'name': fresh['name'], 'resume': fresh['resume']})
        if empty and opened and bare_shell(session, config, directory, ours) == empty:
            close_tab(session, tabs, empty[0])
    notes += [n for n in [release_hold(config)] if n]
    target = tab_for(config, roles[-1])
    inside = os.environ.get('ZELLIJ') is not None
    if background:
        for name in before if opened else []:
            meeting.zellij(session, 'go-to-tab-name', name)
    elif inside and os.environ.get('ZELLIJ_SESSION_NAME') == session:
        meeting.zellij(session, 'go-to-tab-name', target)
    elif inside:
        result['hint'] = ('Your conversations are in zellij session %s. Detach first (Ctrl+o, then d), '
                          'then run: zellij attach %s' % (session, session))
    else:
        result['attach'] = session
        result['trust_hint'] = not trusted(project_of(config))
    return result


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty()


def attach(result):
    """Put the Decider in the conversation from a plain shell; never from a script."""
    session = result['attach']
    if not interactive():
        print('Your conversations are in zellij session %s. Run: zellij attach %s' % (session, session), file=sys.stderr)
        return
    if result.get('trust_hint'):
        print(TRUST_HINT, file=sys.stderr)
    sys.stderr.flush()
    os.execvp('zellij', ['zellij', 'attach', session])


# --- the tab's command ----------------------------------------------------------


def run(role, launch_id, directory):
    directory = Path(directory)
    path = directory / (role + '.json')
    with locked(directory):
        record = load(directory, role)
        if not isinstance(record, dict) or record.get('launch_id') != launch_id or record.get('status') != 'launching':
            print('Squad: this tab belongs to an older launch of the %s session, so it closes. Run squad start.' % role)
            return 3
        wait = bool(record.get('wait_for')) and not trusted(record['project'])
        record.update(pid=os.getpid(), pid_started=started(os.getpid()), status='waiting' if wait else 'running')
        atomic(path, record)
    if wait:
        print('Squad: waiting for the management tab. Answer the folder trust question there first.', flush=True)
        limit = float(os.environ.get('SQUAD_PM_TRUST_WAIT') or 1800)
        poll = float(os.environ.get('SQUAD_PM_POLL') or 2)
        deadline = time.monotonic() + limit
        while not (trusted(record['project']) or ((read(record['wait_for'], {}) or {}).get('hook_seen_at'))):
            if time.monotonic() >= deadline:
                reason = ('gave up after %d minutes waiting for the management session to start '
                          '(its folder trust question was not answered)' % max(1, round(limit / 60)))
                with locked(directory):
                    current = load(directory, role)
                    if isinstance(current, dict) and current.get('launch_id') == launch_id:
                        current.update(status='gave-up', reason=reason)
                        atomic(path, current)
                print('Squad: ' + reason + '. Run squad start again.', flush=True)
                return 4
            time.sleep(poll)
        with locked(directory):
            current = load(directory, role)
            if not isinstance(current, dict) or current.get('launch_id') != launch_id:
                return 3
            current['status'] = 'running'
            atomic(path, current)
            record = current
    os.chdir(record['project'])
    os.execvpe('claude', argv(record), environment(record, os.environ))
    return 0


# --- the SessionStart hook -------------------------------------------------------


HAND = ('Started by hand: messages from the other session may be held for five minutes and then dropped, '
        'and Remote Control is off. Run `squad start` to restart this conversation properly.')
RESEND_AFTER, RESEND_ASKS, BRIEFING_STALE = 1800, 2, 7200


def ago(seconds):
    minutes = max(0, int(seconds // 60))
    return '%d minutes' % minutes if minutes < 120 else '%d hours' % (minutes // 60)


def question_name(rid, item):
    found = re.match(r'QUESTION\s+(q\d+)', relay.first_line(item))
    return found[1] if found else rid


def pending(directory, role):
    """Unacked items addressed to the role and, for management, its questions still unanswered."""
    items = relay.items(directory)
    waiting = [(i, item) for i, item in items.items() if item.get('to') == role and not item.get('acked_at')]
    asked = [(i, item) for i, item in items.items() if role == 'management' and item.get('to') == 'work'
             and item.get('kind') == 'question' and not item.get('acked_at')]
    return waiting, asked


def role_line(record, directory):
    if record['role'] == 'single':
        return ('Squad: main Project Manager session %s, started by squad start in tab %s. Own planning and delivery; '
                'use the project-manager skill and CLI. Preserve pause and reconcile workers before dispatch.'
                % (record['name'], record['tab']))
    waiting, asked = pending(directory, record['role'])
    parts = ['unacked ' + ', '.join(i for i, _ in waiting)] if waiting else ['nothing unacked']
    if asked:
        when = relay.clock()
        parts.append('open questions ' + ', '.join('%s (%s, %s old)' % (question_name(i, item), i,
                     ago(when - float(item.get('added_at') or when))) for i, item in asked))
    return ('Squad: %s session %s; the other session is %s; briefing %s; relay: %s.'
            % (record['role'], record['name'], record['peer'], directory / 'briefing.md', '; '.join(parts)))


@contextmanager
def bounded_lock(directory, wait):
    """The pm directory lock, or False after `wait` seconds."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / 'lock').open('a') as f:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.05)
        yield True


def hook(raw):
    role, launch = os.environ.get('SQUAD_PM_ROLE'), os.environ.get('SQUAD_PM_LAUNCH')
    if not role:
        return by_hand()
    if role not in ROLES or not launch:
        return ''
    payload = json.loads(raw or '{}')
    sid = payload.get('session_id') if isinstance(payload, dict) else None
    if not sid:
        return ''
    directory = pm_dir(settings(os.environ.get('SQUAD_SETTINGS') or None))
    with bounded_lock(directory, float(os.environ.get('SQUAD_PM_HOOK_LOCK_WAIT') or 5)) as got:
        if not got:
            return ''  # fail open: a session never waits on the launcher
        record = load(directory, role)
        if not isinstance(record, dict) or record.get('launch_id') != launch or record.get('session_id') != sid:
            return ''
        record['hook_seen_at'] = time.time()
        record['messaging_socket'] = os.environ.get('CLAUDE_CODE_MESSAGING_SOCKET') or record.get('messaging_socket')
        atomic(directory / (role + '.json'), record)
    return role_line(record, directory)


# --- a session started by hand, and its tab --------------------------------------


def hook_config():
    config = settings(os.environ.get('SQUAD_SETTINGS') or None)
    config.setdefault('project_dir', os.environ.get('SQUAD_PROJECT_DIR') or os.environ.get('CLAUDE_PROJECT_DIR')
                      or os.getcwd())
    config.setdefault('settings_file', os.environ.get('SQUAD_SETTINGS') or '')
    return config


def own_tab():
    """(session, tab id, tab name) of this pane, read from zellij; None when it cannot be told."""
    session, pane = os.environ.get('ZELLIJ_SESSION_NAME'), os.environ.get('ZELLIJ_PANE_ID')
    if os.environ.get('ZELLIJ') is None or not session or not pane:
        return None
    out = subprocess.run(['zellij', '--session', session, 'action', 'list-panes', '--json', '--tab'],
                         text=True, capture_output=True, timeout=5)
    for item in json.loads(out.stdout or '[]') if out.returncode == 0 else []:
        if not item.get('is_plugin') and str(item.get('id')) == pane:
            return session, item['tab_id'], item.get('tab_name')
    return None


def tab_action(session, *args):
    subprocess.run(['zellij', '--session', session, 'action', *args], capture_output=True, timeout=5)


def by_hand():
    """SessionStart without a launched role. With two sessions, a session in a role's tab takes
    that role and gets its whole role text (no system prompt carries it); nothing is renamed,
    because squad start names the tabs. With one, the tab is named conductor_tab as before,
    but only this pane's own tab, by its id: never the tab the Decider happens to look at."""
    config = hook_config()
    found = own_tab()
    if not found:
        return ''
    session, tab_id, name = found
    if mode(config) == 'two':
        if os.environ.get('CLAUDE_CODE_ENTRYPOINT') != 'cli':
            return ''  # a headless run is never a role
        role = {tab_for(config, 'work'): 'work', tab_for(config, 'management'): 'management'}.get(name)
        if not role:
            return ''
        return render(config, role, pm_dir(config), names(config)) + '\n\n' + HAND
    tab = wake.conductor_tab(config)
    tab_action(session, 'rename-tab', '--tab-id', str(tab_id), tab)
    return 'tab: ' + tab


def session_end():
    """SessionEnd: give this pane's own tab its default name back, as the one-session rename did."""
    if os.environ.get('SQUAD_PM_ROLE') or mode(hook_config()) == 'two':
        return
    found = own_tab()
    if found:
        tab_action(found[0], 'undo-rename-tab', '--tab-id', str(found[1]))


# --- the prompt and Stop hooks of a launched role --------------------------------


def matched(raw):
    """(role, pm directory, hook input) for the exact launch and session squad start recorded."""
    role, launch = os.environ.get('SQUAD_PM_ROLE'), os.environ.get('SQUAD_PM_LAUNCH')
    if role not in ('management', 'work') or not launch:
        return None
    payload = json.loads(raw or '{}')
    if not isinstance(payload, dict) or not payload.get('session_id'):
        return None
    directory = pm_dir(hook_config())
    record = load(directory, role)
    if (not isinstance(record, dict) or record.get('launch_id') != launch
            or record.get('session_id') != payload['session_id']):
        return None
    return role, directory, payload


def prompt_hook(raw):
    """UserPromptSubmit, management: what waits for it in the relay, every prompt until acked."""
    found = matched(raw)
    if not found or found[0] != 'management':
        return ''
    waiting, asked = pending(found[1], 'management')
    when, lines = relay.clock(), []
    if waiting:
        lines.append('Relay items for you, not acked yet (the text of each: squad relay list --json). First run '
                     'squad relay seen ID: on "new", write the labelled message, then squad relay ack ID; on '
                     '"seen", it is a repeat, so write nothing and run squad relay ack ID:')
        lines += ['- %s, %s old: %s' % (i, ago(when - float(item.get('added_at') or when)), relay.first_line(item))
                  for i, item in waiting]
    if asked:
        lines.append('Questions you asked the work session, not answered yet:')
        lines += ['- %s (%s), asked %s ago' % (question_name(i, item), i, ago(when - float(item.get('added_at') or when)))
                  for i, item in asked]
    if not lines:
        return ''
    return json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',
                                              'additionalContext': '\n'.join(lines)}})


def dirty_verdict(raw):
    """Stop, the unsaved-work warning in a session whose variables say management: 'quiet' for the
    management session the record names, 'warn' for any other session (one that inherited the
    variables, say). A record that cannot be read leaves the variables to decide: 'quiet'."""
    launch = os.environ.get('SQUAD_PM_LAUNCH')
    if os.environ.get('SQUAD_PM_ROLE') != 'management' or not launch:
        return 'warn'
    try:
        payload = json.loads(raw or '{}')
        record = load(pm_dir(hook_config()), 'management')
    except (OSError, ValueError):
        return 'quiet'
    if not isinstance(record, dict):
        return 'quiet'
    sid = payload.get('session_id') if isinstance(payload, dict) else None
    return 'quiet' if record.get('launch_id') == launch and record.get('session_id') == sid else 'warn'


def setting(config, key, default):
    # board_status_time and board_quiet_days (0.9.x) are read for one release.
    return str(config.get(key) or config.get('board_' + key) or default).strip()


# Settings of board chat, retired: read without error, ignored, named once.
RETIRED = ('board_chat', 'board_log_days')
RENAMED = {'board_status_time': 'status_time', 'board_quiet_days': 'quiet_days'}


def file_keys(config):
    """The keys the settings file's front matter itself sets."""
    try:
        lines = Path(config.get('settings_file') or '').read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return set()
    keys = set()
    for line in lines[1:] if lines and lines[0].rstrip() == '---' else []:
        if line.rstrip() in ('---', '...'):
            break
        name, sep, _ = line.partition(':')
        if sep and name and not name[0].isspace():
            keys.add(name.strip())
    return keys


def retired_notice(config):
    """One line naming the retired board chat keys this project still sets, or ''."""
    found = [key for key in RETIRED if key in file_keys(config)]
    if not found:
        return ''
    return ('board chat is retired: %s in %s %s ignored, so delete %s. Every Project Manager message shows now; '
            'set pm_sessions: two for a management session that reports to you in labelled messages.'
            % (' and '.join(found), '/'.join(Path(config.get('settings_file') or 'squad.local.md').parts[-2:]),
               'is' if len(found) == 1 else 'are', 'it' if len(found) == 1 else 'them'))


def default_notice(config):
    """One line while the settings file has no pm_sessions line, or ''. No state: it shows at every start until
    the line is written, with either value."""
    if 'pm_sessions' in file_keys(config):
        return ''
    return ('two conversations: pm_sessions is not set and two is the default from 0.10.0, so you talk to a '
            'management session while a work session runs the agents in another tab; '
            'write pm_sessions: one in .claude/squad.local.md to keep one')


def renamed_notes(config):
    """A line per renamed key this project still sets: read for this release only."""
    present = file_keys(config)
    try:
        two = mode(config) == 'two'
    except ValueError:
        two = False
    first = ('%s is read as %s for this release; rename it' if two else
             '%s is read as %s for this release, and only with pm_sessions: two; with one session it does nothing')
    return [first % (old, new) for old, new in RENAMED.items() if old in present and new not in present] + [
            '%s is ignored because %s is set; delete it' % (old, new)
            for old, new in RENAMED.items() if old in present and new in present]


def quiet(items, when, days):
    """No item for the Decider added over the last `days` working days (and the relay is older)."""
    added = [float(item['added_at']) for item in items.values() if item.get('added_at')]
    if not added:
        return False
    mine = [float(item['added_at']) for item in items.values() if item.get('to') == 'management' and item.get('added_at')]
    start, counted = when, 0
    while counted < days:
        start -= 86400
        counted += time.localtime(start).tm_wday < 5
    return max(mine) < start if mine else min(added) < start


def touch(path, when=None):
    path.touch()
    if when is not None:
        os.utime(path, (when, when))


def status_ask(config, directory, items, when):
    """(reason, write) for today's STATUS or the quiet-days line, or None. Each has its own mark,
    so a morning quiet-days ask never uses up the evening STATUS: each at most once a working day."""
    local = time.localtime(when)
    today = time.strftime('%Y-%m-%d', local)
    if local.tm_wday > 4 or (directory / ('status-sent-' + today)).exists():
        return None
    clock = re.fullmatch(r'([01]?\d|2[0-3]):([0-5]\d)', setting(config, 'status_time', '17:30'))
    days = setting(config, 'quiet_days', '2')
    if clock and (local.tm_hour, local.tm_min) >= (int(clock[1]), int(clock[2])):
        mark = directory / ('status-asked-' + today)
        reason = ("Send today's STATUS facts to the management session, first line FOR DECIDER: STATUS: squad relay "
                  "add --to management --kind status --file F, then send that same text with its ref line.")
    elif days.isdigit() and int(days) > 0 and quiet(items, when, int(days)):
        mark = directory / ('quiet-asked-' + today)
        reason = ('Nothing has gone to the management session for the Decider in %s working days: send it a '
                  'one-line STATUS through the relay (is the goal on track for its date?).' % days)
    else:
        return None
    if mark.exists():
        return None
    return reason, lambda: touch(mark)


def briefing_ask(directory, when):
    """(reason, write) when the briefing's "as of" line is over two hours old or missing, or None:
    once per two hours. The time is UTC, written by date -u and read as UTC."""
    path, mark = directory / 'briefing.md', directory / 'briefing-asked'
    try:
        if when - mark.stat().st_mtime < BRIEFING_STALE:
            return None
    except OSError:
        pass
    try:
        first = (path.read_text().splitlines() or [''])[0]
        as_of = calendar.timegm(time.strptime(re.match(r'as of (\d{4}-\d\d-\d\d \d\d:\d\d) UTC', first)[1],
                                              '%Y-%m-%d %H:%M'))
    except (OSError, TypeError, ValueError):
        as_of = None
    if as_of is not None and when - as_of < BRIEFING_STALE:
        return None
    return (('The briefing %s is %s. Rewrite it, under 60 lines: line 1 "as of <time> UTC", the time from '
             "date -u +'%%Y-%%m-%%d %%H:%%M', then goal, state, next, open asks, budget."
             % (path, 'missing' if as_of is None else 'over two hours old')),
            lambda: touch(mark, when))


def alert_ask(rid, item):
    return ('Relay item %s (%s) is still not acked after two resends. Post it as an alert, with that first line '
            'and the item\'s text (squad relay list --json), inline: squad alert --text=\'TEXT\' (single quotes; '
            'an apostrophe is \'\\\'\'). No file is needed.'
            % (rid, relay.first_line(item)))


def stop_hook(raw):
    """Stop, work: block one turn end with every ask that is due, never while already continuing.
    Every ask is worked out first; the marks and counters are written only once the reply is
    built, and an ask whose mark cannot be written is dropped, so nothing is asked without a mark
    and no mark is written for an ask that was never made."""
    found = matched(raw)
    if not found or found[0] != 'work' or found[2].get('stop_hook_active'):
        return ''
    directory, when = found[1], relay.clock()
    items = relay.items(directory)
    asks = []  # (reason, write)
    waiting = {i: item for i, item in items.items() if item.get('to') == 'management' and not item.get('acked_at')}
    due = [i for i, item in waiting.items() if int(item.get('resend_asks') or 0) < RESEND_ASKS
           and when - max(float(item.get(k) or 0) for k in ('added_at', 'last_sent_at', 'resend_asked_at'))
           >= RESEND_AFTER]
    if due:
        counts = {i: int(items[i].get('resend_asks') or 0) + 1 for i in due}
        number = (str(counts[due[0]]) if len(set(counts.values())) == 1
                  else 'N, N being %s' % ', '.join('%d for %s' % (counts[i], i) for i in due))
        # Claude Code drops a peer message identical to the sender's previous one, so the
        # ref line carries the resend count; the receiver dedupes by id, not by text.
        asks.append(('Resend relay items %s to the management session, unchanged, but with the last line '
                     'ref: <id> (resend %s), because a message identical to the previous one is dropped; then '
                     'squad relay sent ID --result delivered|failed for each.' % (', '.join(due), number),
                     lambda: [relay.note(directory, i, resend_asks=int(items[i].get('resend_asks') or 0) + 1,
                                         resend_asked_at=when) for i in due]))
    for i, item in waiting.items():
        if (item.get('kind') in ('decision', 'warning') and int(item.get('resend_asks') or 0) >= RESEND_ASKS
                and not item.get('alert_asked_at')
                and when - float(item.get('resend_asked_at') or 0) >= RESEND_AFTER):
            asks.append((alert_ask(i, item), lambda i=i: relay.note(directory, i, alert_asked_at=when)))
    for i, item in items.items():
        if (item.get('to') == 'work' and item.get('kind') == 'question' and not item.get('acked_at')
                and not item.get('question_asked_at')):
            q = question_name(i, item)
            asks.append(('Answer question %s from the management session (relay item %s): send FOR DECIDER: '
                         'ANSWER %s through the relay, then squad relay ack %s.' % (q, i, q, i),
                         lambda i=i: relay.note(directory, i, question_asked_at=when)))
    asks += [a for a in (status_ask(hook_config(), directory, items, when), briefing_ask(directory, when)) if a]
    reasons = []
    for reason, write in asks:
        try:
            write()
        except (OSError, ValueError):
            continue
        reasons.append(reason)
    return json.dumps({'decision': 'block', 'reason': '\n'.join(reasons)}) if reasons else ''


def status(config):
    directory = pm_dir(config)
    out = {}
    for role in ROLES:
        record = load(directory, role)
        if record is not None:
            out[role] = {'record': record, 'live': live(record)}
    return out


def main(args=None):
    args = sys.argv[1:] if args is None else args
    hooks = {'_hook': hook, '_prompt': prompt_hook, '_stop': stop_hook, '_end': lambda raw: session_end(),
             '_dirty': dirty_verdict,
             '_retired': lambda raw: retired_notice(hook_config())}
    if args[:1] and args[0] in hooks:
        try:
            line = hooks[args[0]](sys.stdin.read() if not sys.stdin.isatty() else '')
        except Exception:  # noqa: BLE001 -- a hook never fails a session
            line = ''
        if line:
            print(line)
        return 0
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    runner = sub.add_parser('_run')
    runner.add_argument('role', choices=ROLES)
    runner.add_argument('launch_id')
    runner.add_argument('--dir')
    begin = sub.add_parser('start')
    begin.add_argument('--role', choices=('management', 'work', 'both'), default='both')
    begin.add_argument('--topic', choices=('planning', 'retro', 'delivery'), default='delivery')
    for flag in ('--background', '--repair', '--dry-run'):
        begin.add_argument(flag, action='store_true')
    sub.add_parser('status').add_argument('--json', action='store_true')
    a = parser.parse_args(args)
    config = settings(os.environ.get('SQUAD_SETTINGS_FILE') or os.environ.get('SQUAD_SETTINGS') or None)
    if a.command == '_run':
        return run(a.role, a.launch_id, a.dir or pm_dir(config))
    config.setdefault('project_dir', os.environ.get('SQUAD_PROJECT_DIR') or os.getcwd())
    config.setdefault('settings_file', os.environ.get('SQUAD_SETTINGS') or str(Path(config['project_dir']) / '.claude/squad.local.md'))
    if a.command == 'status':
        print(json.dumps(status(config), indent=2))
        return 0
    result = start(config, a.role, a.topic, a.background, a.repair, a.dry_run)
    print(json.dumps(result, indent=2))
    if result.get('attach'):
        attach(result)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError) as exc:
        print('squad start: ' + str(exc), file=sys.stderr)
        sys.exit(1)
