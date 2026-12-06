#!/usr/bin/env python3
"""The Project Manager's sessions from outside them (Claude Code only): the
conductor's check, `squad stop`, the role lines of `squad status` and the
checks `squad doctor` adds for them. No command here sends anything to a model.

    pm_cli.py conductor-check [--dry-run]   one line for conductor.sh (fields split by \\x1f)
    pm_cli.py stop [--force]
    pm_cli.py status-lines
    pm_cli.py doctor                        exit 1 when a check fails
"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import pm_sessions as pm
from squad_runtime import settings
import wake

STARTING = 300   # seconds a launch is left to finish before its record counts as dead
SEP = '\x1f'


def load_config():
    path = wake.find_settings()
    if not path:
        raise ValueError('No Squad settings found: run this inside the project, or set SQUAD_SETTINGS')
    config = settings(str(path))
    config.setdefault('project_dir', os.environ.get('SQUAD_PROJECT_DIR') or str(path.resolve().parent.parent))
    config['settings_file'] = str(path)
    return config


def records(config):
    directory = pm.pm_dir(config)
    roles = ('work', 'management') if pm.mode(config) == 'two' else ('single',)
    return [(role, pm.load(directory, role)) for role in roles]


def starting(record, at):
    return (isinstance(record, dict) and record.get('status') == 'launching'
            and at - float(record.get('started_at') or 0) < STARTING)


def activity(config, record):
    """The conductor's activity record for this role's conversation, or None."""
    sid = isinstance(record, dict) and record.get('session_id')
    found = wake.read_json(wake.sessions_dir(config) / ('%s.json' % sid)) if sid else None
    return found if isinstance(found, dict) else None


# --- the conductor --------------------------------------------------------------


def restore_management(config, at, dry_run, session=None):
    """Reopen a lost management session, resumed and with no prompt, so it costs no turn.

    It opens in the zellij session the work runs in: with no conductor_session
    in the file, the timer's environment names none, and the default would
    put the two sessions apart.
    """
    record = pm.load(pm.pm_dir(config), 'management')
    if pm.live(record):
        return ''
    if record == 'unreadable':
        return 'the management record cannot be read, so it is not reopened; run squad start --repair'
    if not pm.resumable(record):
        return 'the management session has no conversation to resume; run squad start to open it'
    if starting(record, at):
        return 'the management session is still starting'
    if dry_run:
        return 'would reopen the management session in the background, resumed'
    try:
        pm.start(dict(config, meeting_zellij_session=session) if session else config,
                 role='management', background=True)
    except (ValueError, OSError, KeyError) as error:
        return 'the management session could not be reopened: %s' % error
    return 'management session reopened in tab %s, resumed with no prompt' % pm.tab_for(config, 'management')


def conductor_check(config, dry_run=False):
    """(mode, state, session, tab, note). With two sessions, liveness is the work record's process."""
    at = time.time()
    if pm.mode(config) == 'one':
        # Only a live record names the session: a stale one from a squad start
        # elsewhere would send the tick to look for a tab that is not there, and
        # a second Project Manager could start beside one started by hand.
        single = pm.load(pm.pm_dir(config), 'single')
        return 'one', '', (single.get('zellij_session') if pm.live(single) else '') or '', '', ''
    hold = wake.hold_in_force(config, at)
    if hold:
        return 'two', 'skip', '', '', 'hold: %s' % wake.describe_hold(hold)
    work = pm.load(pm.pm_dir(config), 'work')
    if pm.live(work):
        return 'two', 'alive', work['zellij_session'], work['tab'], restore_management(
            config, at, dry_run, work.get('zellij_session'))
    if starting(work, at):
        return 'two', 'skip', '', '', 'the work session was opened %ds ago and is still starting' % (
            at - float(work.get('started_at') or 0))
    # The dead records name the session to start in, so SQUAD_MEETING_ZELLIJ_SESSION carries it.
    management = pm.load(pm.pm_dir(config), 'management')
    session = next((r.get('zellij_session') for r in (work, management) if isinstance(r, dict) and r.get('zellij_session')), '')
    return 'two', 'start', session, '', ''


# --- squad stop -----------------------------------------------------------------


def running(config, record, at):
    """What a closed tab would cut short in this conversation, as lines; [] when nothing."""
    if not pm.live(record):
        return []
    seen = activity(config, record)
    if seen is None:
        return ['the %s session has no activity record, so whether a turn is running cannot be told' % record['role']]
    found = []
    busy = wake.busy_reason(seen, at)
    if busy:
        found.append('the %s session: %s' % (record['role'], busy))
    pending = (seen.get('pending_background') or 0) + (seen.get('pending_crons') or 0)
    if pending:
        found.append('the %s session: %d background task(s) or scheduled wake-up(s) still due to report back'
                     % (record['role'], pending))
    return found


def set_hold(config, at):
    current = wake.hold_in_force(config, at, tidy=False)
    raw = wake.read_json(wake.hold_path(config))
    if current and isinstance(raw, dict) and raw.get('set_by') == 'squad-stop':
        return 'The conductor hold that squad stop set is still in force.'
    if current:
        return 'A conductor hold is already in force and stays as it is: %s.' % wake.describe_hold(current)
    wake.write_json(wake.hold_path(config), {'reason': 'squad stop: the Project Manager sessions are stopped',
                                             'until': None, 'set_at': at, 'set_by': 'squad-stop'})
    wake.cancel_pending(config)
    return 'Conductor hold set: nothing is started or woken until squad start.'


def stop_wait(default=10.0):
    """Seconds squad stop waits for closed conversations to end: SQUAD_PM_STOP_WAIT when it is a
    finite number from 0 up, else the default (read after the tabs close, so it must never raise)."""
    try:
        value = float(os.environ.get('SQUAD_PM_STOP_WAIT') or default)
    except ValueError:
        return default
    return value if math.isfinite(value) and value >= 0 else default


def stop(config, force=False):
    at = time.time()
    print(set_hold(config, at))
    found = [(role, record) for role, record in records(config) if isinstance(record, dict)]
    work = [record for role, record in found if role in ('work', 'single')]
    busy = [] if force else [line for record in work for line in running(config, record, at)]
    # A turn in management is the Decider's own (from the phone, say), so even
    # --force does not cut it. Without an activity record nothing can be told,
    # and a management session is not held open for that.
    management = next((record for role, record in found if role == 'management'), None)
    seen = activity(config, management) if pm.live(management) else None
    turn = wake.busy_reason(seen, at) if seen else ''
    if turn:
        busy.append('the management session: %s' % turn)
    if busy:
        print('Not stopped, because closing the tabs now would cut this short:')
        for line in busy:
            print('  ' + line)
        print('The conductor stays held until squad start, and its scheduled wake-ups are cancelled.')
        print('Run squad stop again when it has finished%s.' % (
            '' if turn else ', or squad stop --force to close them anyway'))
        if turn:
            print('--force does not close a management session in a turn: let the turn end, or press Esc in its tab.')
        return 1
    closed, ending = [], []
    for role, record in found:
        session, tab_id = record.get('zellij_session'), record.get('tab_id')
        if not session or tab_id is None:
            continue
        try:
            tabs, _panes = pm.layout(session)
        except (ValueError, KeyError, OSError):
            continue
        # Only a live record's tab: a dead record's tab id may now name another conversation's tab.
        if tabs.get(tab_id) == record.get('tab') and pm.live(record):
            pm.close_tab(session, tabs, tab_id)
            closed.append('%s (tab %s)' % (role, record['tab']))
            ending.append((role, record))
    print('Closed: %s.' % (', '.join(closed) if closed else 'no tab was open'))
    # A closed tab's Claude Code takes a moment to exit; until it has, squad status says live.
    wait = stop_wait()
    deadline = time.monotonic() + wait
    while any(pm.live(record) for _, record in ending) and time.monotonic() < deadline:
        time.sleep(0.2)
    left = [role for role, record in ending if pm.live(record)]
    if left:
        print('Still ending after %d seconds: %s; squad status shows it live until its process exits.'
              % (round(wait), ', '.join(left)))
    print('The conversations stay resumable: squad start resumes them and releases the hold.')
    return 0


# --- squad status ---------------------------------------------------------------


def status_lines(config):
    at = time.time()
    lines = []
    for role, record in records(config):
        if record is None:
            continue
        if record == 'unreadable':
            lines.append('%s: the record cannot be read; run squad start --repair' % role)
            continue
        seen = activity(config, record) or {}
        alive = pm.live(record)
        state = ('busy' if wake.busy_reason(seen, at) else 'idle') if alive and seen else '-'
        last = wake.stamp(seen['last_stop_at']) if seen.get('last_stop_at') else 'none'
        pending = [i for i, _ in pm.pending(pm.pm_dir(config), role)[0]] if role != 'single' else []
        # A record from before pm_push has no push key: the management session pushed then.
        push = record.get('push', role == 'management')
        # A record from before permission_mode_from names only the mode it passed, if any.
        mode = record.get('permission_mode_from') or record.get('permission_mode') or 'not recorded'
        # A record from before pm_connectors started with the account's connectors.
        reach = 'on' if record.get('connectors', True) else 'off'
        lines.append('%s: tab %s, name %s, %s, %s, last turn %s, relay %s, Remote Control %s, push %s, connectors %s, '
                     'mode %s' % (
            role, record.get('tab'), record.get('name'), 'live' if alive else 'dead', state, last,
            ('unacked ' + ', '.join(pending)) if pending else 'nothing unacked',
            'on' if record.get('remote_control') else 'off', 'on' if push else 'off', reach, mode))
    return lines


# --- squad doctor ---------------------------------------------------------------


def inbound_refused(config):
    """A settings file whose crossSessionInbound refuse beats the launcher's --settings, or None.

    Every file is read: a refuse in any of them wins, so a local accept does
    not hide a project or managed refuse.
    """
    project = Path(pm.project_of(config))
    for path in (Path('/etc/claude-code/managed-settings.json'), project / '.claude/settings.local.json',
                 project / '.claude/settings.json'):
        try:
            value = json.loads(path.read_text()).get('crossSessionInbound')
        except (OSError, ValueError, AttributeError):
            continue
        if value == 'refuse':
            return path
    return None


def hand_started(config, role, record):
    """A live conversation in this role's tab that the launcher did not start, as (tab, session id), or None."""
    session = (record.get('zellij_session') if isinstance(record, dict) else None) or wake.conductor_session(config)
    tab = pm.tab_for(config, role)
    try:
        tabs, panes = pm.layout(session)
    except (ValueError, KeyError, OSError):
        return None
    lives = [r for r in (pm.load(pm.pm_dir(config), name) for name in pm.ROLES) if pm.live(r)]
    found = pm.stranger(config, session, tabs, panes, role, pm.activity(config, session), lives)
    return (tab, found.get('session_id')) if found else None


def remote_and_push(config):
    """What pm_remote_control and pm_push do to the launched sessions."""
    out = []
    for key, what in (('pm_remote_control', 'Remote Control'), ('pm_push', 'push notifications')):
        try:
            on = pm.switch(config, key)
        except ValueError as error:
            out.append(('FAIL', '%s; squad start refuses until it is' % error))
            continue
        if on and pm.mode(config) != 'two':
            out.append(('NOTE', '%s: pm_sessions is one, so squad adds nothing for it to the single session (%s: on); your own Claude Code startup setting still applies to that session' % (what, key)))
            continue
        out.append(('NOTE', '%s on for the management session (%s: on); it needs the Claude app and a claude.ai '
                    'subscription login' % (what, key)) if on else
                   ('OK', '%s off for every launched session (%s: off), whatever your own Claude Code settings say'
                    % (what, key)))
    return out


def connectors(config):
    """What pm_connectors does to the launched sessions."""
    try:
        value = pm.connectors(config)
    except ValueError as error:
        return ('FAIL', '%s; squad start refuses until it is' % error)
    if value == 'on':
        return ('NOTE', 'launched sessions load your claude.ai connectors (pm_connectors: on); work-off or off '
                'starts them without')
    who = 'every launched session' if value == 'off' else 'the work session' + (
        '' if pm.mode(config) == 'two' else ' (here the single session)')
    return ('OK', 'claude.ai connectors off for %s (pm_connectors: %s), whatever your own Claude Code settings say'
            % (who, value))


def doctor(config):
    checks = []   # (status, text); status is OK, FAIL or NOTE
    two = pm.mode(config) == 'two'
    if shutil.which('claude'):
        out = subprocess.run(['claude', '--version'], capture_output=True, text=True).stdout
        version = re.search(r'(\d+)\.(\d+)\.(\d+)', out)
        ok = bool(version and tuple(map(int, version.groups())) >= pm.CLAUDE_FLOOR)
        checks.append(('OK' if ok else 'FAIL', 'Claude Code >= 2.1.236 for the Project Manager sessions' +
                       ('' if ok else ' (found %s; run claude update)' % (version[0] if version else 'no version'))))
    if shutil.which('zellij'):
        out = subprocess.run(['zellij', 'action', 'new-tab', '--help'], capture_output=True, text=True).stdout
        checks.append(('OK' if 'INITIAL_COMMAND' in out else 'FAIL', 'zellij new-tab takes a command'))
    if config.get('work_permission_mode') == 'bypassPermissions':
        ok = pm.bypass_accepted()
        checks.append(('OK' if ok else 'FAIL', 'bypass mode accepted for work_permission_mode' + ('' if ok else
                       ': run `claude --permission-mode bypassPermissions` once in this folder and accept, '
                       'or unset work_permission_mode')))
    if two:
        refused = inbound_refused(config)
        checks.append(('FAIL' if refused else 'OK', 'messages between the two sessions are accepted' + (
            ': %s sets crossSessionInbound to refuse, which beats the launcher\'s accept; remove it' % refused
            if refused else '')))
        own = pm.names(config)
        checks.append(('OK' if own['work'] != own['management'] else 'FAIL', 'the two sessions have distinct names'))
        for role, record in records(config):
            if record == 'unreadable':
                checks.append(('FAIL', 'the %s record cannot be read: run squad start --repair' % role))
                continue
            checks.append(('OK' if pm.live(record) else 'NOTE', 'the %s session %s' % (
                role, 'runs' if pm.live(record) else 'is not running; squad start opens it')))
            other = hand_started(config, role, record)
            if other:
                checks.append(('FAIL', 'tab %s holds a conversation started by hand, not by squad start: type /exit '
                               'there, then run squad start' % other[0]))
    checks += remote_and_push(config)
    checks.append(connectors(config))
    retired = pm.retired_notice(config)
    if retired:
        checks.append(('NOTE', retired))
    checks += [('NOTE', line) for line in pm.renamed_notes(config)]
    return checks


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('conductor-check').add_argument('--dry-run', action='store_true')
    sub.add_parser('stop').add_argument('--force', action='store_true')
    sub.add_parser('status-lines')
    sub.add_parser('doctor')
    a = parser.parse_args(args)
    config = load_config()
    if a.command == 'conductor-check':
        print(SEP.join(str(f).replace('\n', ' ') for f in conductor_check(config, a.dry_run)))
        return 0
    if a.command == 'stop':
        return stop(config, a.force)
    if a.command == 'status-lines':
        for line in status_lines(config):
            print(line)
        return 0
    checks = doctor(config)
    for status, text in checks:
        print('%-4s %s' % (status, text))
    return int(any(status == 'FAIL' for status, _ in checks))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        print('squad: ' + str(exc), file=sys.stderr)
        sys.exit(2)
