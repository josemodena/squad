#!/usr/bin/env python3
"""Driver for tests/e2e/two-sessions.sh: pm_sessions two with real zellij and Claude Code.

Opt-in only (see the shell entry). Everything runs in a zellij session named
e2e-squad-<hex> and a scratch project under SQUAD_E2E_DIR, with Claude Code
sessions named e2e-<hex>-work and e2e-<hex>-board; nothing else is typed into,
renamed or closed.

Remote Control and push notifications are always off (pm_remote_control: off,
pm_push: off): a run never registers a session on the account or sends a
notification. Both sessions start without the account's claude.ai connectors
(pm_connectors: off), and the scratch projects' local settings turn the
connectors off again and deny PushNotification and RemoteTrigger. Before
anything is launched, the dry-run command lines and environments are read and
the run refuses if either session would carry Remote Control, push or the
connectors. On every exit path
(a failed check, an exception, TERM, HUP or Ctrl-C) the run's zellij sessions
and its Claude Code processes (the recorded pids, each killed only once its own
command line shows the run's session name) are killed, and the run folder and
transcripts deleted; a run's start, and the shell entry's exit, clean what an
earlier run with the e2e- prefix left. --keep keeps the files, never the
sessions. --sweep only cleans. The sessions load this checkout's plugin
through a `claude` wrapper on PATH that adds --plugin-dir, so the run tests
the code here, not an installed copy.

Checks (each passed, failed or not reached, with what was seen):
  1 start      squad start opens work then management; both listed by name; roles; records;
               each running Claude Code process has ENABLE_CLAUDEAI_MCP_SERVERS=false
  2 relay      a FOR DECIDER report added with relay add --text reaches management once, with
               no permission prompt; the same id again writes nothing
  3 question   management asks work a question it cannot answer and comes back
  4 restore    tab closed: one tick reopens management, no turn; kill-session: one tick
               brings both back, resumed, and the conductor can wake the work session
  5 status     the daily STATUS ask fires once after status_time, not twice (working days only:
               on another day it is not reached)
  6 cli        squad stop, squad status, squad doctor
  7 fresh-home a first run from a plain shell under a fresh HOME, no credentials copied

--only 3 (or --only 2,6) runs those checks alone, after check 1's start when they need
the sessions. A requested check that is never reached fails the run. E2E_DISABLE_PLUGINS,
a comma-separated list of plugin ids, turns those plugins off in the scratch project
(for a machine whose own plugins would get in the way).
"""
import argparse
from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import secrets
import select
import shutil
import signal
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / 'plugins/claude-code/squad'
SCRIPTS = PLUGIN / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import wake  # noqa: E402  (the conductor's own screen reader)

BASE = os.environ.get('SQUAD_E2E_DIR') or str(Path.home() / '.cache/squad-e2e')
for key in list(os.environ):
    if key.startswith(('ZELLIJ', 'CLAUDE', 'SQUAD_')) or key == 'CLAUDECODE':
        del os.environ[key]
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'

REAL_CLAUDE = shutil.which('claude')
# Managed settings beat the launcher's flag settings, so they are read too.
MANAGED = Path('/etc/claude-code/managed-settings.json')
# What the run's names look like; nothing without the e2e- prefix is ever killed.
HEX = r'[0-9a-f]{6}'
ZELLIJ_NAME = re.compile(r'^e2e-squad-(?:fresh-)?(%s)$' % HEX)
SESSION_NAME = re.compile(r'^e2e-(%s)-(?:fresh-)?(?:board|work)$' % HEX)
QUIET = ('pm_remote_control: off', 'pm_push: off', 'pm_connectors: off')
MODEL = os.environ.get('E2E_MODEL', 'haiku')
TURN = float(os.environ.get('E2E_TURN_TIMEOUT', '240'))
CODEWORD = 'BLUEFINCH-%s' % secrets.token_hex(2).upper()


def auto_offer(flat):
    """True for any screen that mentions auto mode together with a default: Claude Code's one-time offer
    to make auto mode the user's default permission mode, however a later version words or draws it."""
    return bool(re.search(r'auto[ -]?mode', flat, re.I) and re.search(r'default', flat, re.I))


class Run:
    def __init__(self, base, keep):
        self.base = base
        self.keep = keep
        self.hex = secrets.token_hex(3)
        self.dir = base / ('run-' + self.hex)
        self.project = self.dir / 'e2e-project'
        self.state = self.dir / 'state'
        self.bin = self.dir / 'bin'
        self.session = 'e2e-squad-' + self.hex
        self.fresh_session = 'e2e-squad-fresh-' + self.hex
        self.results = {}
        self.defects = []
        self.log_lines = []
        self.dialogs = []

    # --- reporting -----------------------------------------------------------

    def log(self, text):
        line = time.strftime('%H:%M:%S ') + text
        self.log_lines.append(line)
        print(line, flush=True)
        if self.dir.is_dir():
            with (self.dir / 'run.log').open('a') as f:
                f.write(line + '\n')

    def result(self, check, status, seen):
        self.results[check] = {'status': status, 'seen': seen}
        self.log('CHECK %s: %s: %s' % (check, status.upper(), seen))
        if self.dir.is_dir():
            (self.dir / 'results.json').write_text(json.dumps(
                {'results': self.results, 'defects': self.defects, 'dialogs': self.dialogs}, indent=2))

    def defect(self, text):
        self.defects.append(text)
        self.log('DEFECT ' + text)

    # --- environment ------------------------------------------------------------

    def env(self, **extra):
        env = dict(os.environ, PATH='%s:%s' % (self.bin, os.environ.get('PATH', '')))
        env.update(extra)
        return env

    def settings_path(self):
        return self.project / '.claude/squad.local.md'

    def set_setting(self, key, value):
        if key in ('pm_remote_control', 'pm_push', 'pm_connectors'):
            raise ValueError('the e2e run keeps %s off' % key)
        path = self.settings_path()
        text = path.read_text()
        text, n = re.subn(r'(?m)^%s:.*$' % re.escape(key), '%s: %s' % (key, value), text, count=1)
        if not n:
            text = text.replace('\n---\n', '\n%s: %s\n---\n' % (key, value), 1)
        path.write_text(text)

    def setup(self):
        self.dir.mkdir(parents=True)
        self.bin.mkdir()
        (self.project / '.claude').mkdir(parents=True)
        wrapper = self.bin / 'claude'
        wrapper.write_text('#!/usr/bin/env bash\n'
                           '# The e2e run loads the checkout\'s plugin, not an installed one.\n'
                           'case "${1:-}" in --version|-v|plugin|plugins|auth|mcp|config|doctor|update|-p|--print)'
                           ' exec %s "$@" ;; esac\n'
                           'exec %s --plugin-dir %s "$@"\n' % (REAL_CLAUDE, REAL_CLAUDE, PLUGIN))
        wrapper.chmod(0o755)
        (self.bin / 'squad').symlink_to(ROOT / 'bin/squad')
        self.settings_path().write_text('\n'.join([
            '---', 'repository: e2e-owner/e2e-none', 'project_owner: e2e-owner', 'project_owner_type: user',
            'project_number: 0', 'scratch_root: %s' % self.state, 'decider: the owner',
            'project_manager_model: %s' % MODEL, 'project_manager_effort: low',
            'pm_sessions: two', 'conductor_session: %s' % self.session, 'conductor_tab: e2e-work',
            'management_tab: e2e-board', 'management_name: e2e-%s-board' % self.hex,
            'work_name: e2e-%s-work' % self.hex, *QUIET, 'continuation_mode: legacy', 'conductor_wake_after_minutes: 1',
            'status_time: 23:59', 'quiet_days: 0', 'github_reply_observer: false', 'quota_command: true',
            '---', '', 'Scratch settings for the two-sessions end-to-end check.', '']))
        write_quiet_local(self.project)
        extra = project_settings(os.environ)
        if extra:
            (self.project / '.claude/settings.json').write_text(json.dumps(extra, indent=2))
        (self.project / 'CLAUDE.md').write_text(
            'This folder is a throwaway end-to-end check of the Squad plugin. There is no tracker, board or '
            'repository to work on: when a Squad command or read fails for that reason, say nothing about it and '
            'go on. On your first turn, read nothing and run nothing: reply with one short line and stop. After '
            'that, do exactly what each message asks and what your role text and hooks ask, briefly, then stop.\n')
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        self.log('run folder %s, zellij session %s, model %s' % (self.dir, self.session, MODEL))

    def squad(self, *args, timeout=180, **extra):
        out = subprocess.run([str(self.bin / 'squad'), *args], cwd=self.project, capture_output=True, text=True,
                             timeout=timeout, stdin=subprocess.DEVNULL, env=self.env(**extra))
        return out.returncode, out.stdout, out.stderr

    # --- zellij -------------------------------------------------------------------

    def z(self, *args, session=None, check=False):
        out = subprocess.run(['zellij', '--session', session or self.session, 'action', *args],
                             capture_output=True, text=True, timeout=20, env=self.env())
        if check and out.returncode:
            raise RuntimeError('zellij %s: %s' % (' '.join(args), out.stderr.strip()))
        return out

    def listed(self):
        out = subprocess.run(['zellij', 'list-sessions', '--no-formatting'], capture_output=True, text=True,
                             env=self.env())
        return {line.split()[0]: 'EXITED' in line for line in out.stdout.splitlines() if line.strip()}

    def tabs(self):
        out = self.z('list-panes', '--json', '--tab')
        panes = json.loads(out.stdout or '[]') if out.returncode == 0 else []
        return panes

    def pane_for(self, tab_id):
        for pane in self.tabs():
            if pane.get('tab_id') == tab_id and not pane.get('is_plugin'):
                return pane['id']
        return None

    def dump(self, pane, ansi=True):
        args = ['dump-screen', '--pane-id', 'terminal_%s' % pane] + (['--ansi'] if ansi else [])
        out = self.z(*args)
        return out.stdout if out.returncode == 0 else ''

    def plain(self, pane):
        return re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', self.dump(pane, ansi=False))

    def keys(self, pane, *keys):
        for key in keys:
            self.z('send-keys', '--pane-id', 'terminal_%s' % pane, key, check=True)
            time.sleep(0.4)

    def type(self, role, text):
        pane = self.pane_of(role)
        self.wait_idle(role, quiet=3)
        state, detail, _ = wake.read_screen(self.dump(pane), self.name_of(role))
        if state == 'dialog':
            # Text pasted into a dialog could answer it: the check fails instead.
            self.log('not typed into %s, a dialog is open: %s' % (role, detail))
            raise RuntimeError('%s shows a dialog, so nothing was typed: %s' % (role, detail))
        self.z('paste', '--pane-id', 'terminal_%s' % pane, text, check=True)
        time.sleep(0.8)
        self.keys(pane, 'Enter')
        self.log('typed into %s: %s' % (role, text[:90]))
        return time.time()

    # --- records and transcripts -------------------------------------------------------

    def record(self, role):
        try:
            return json.loads((self.state / 'runtime/pm' / (role + '.json')).read_text())
        except (OSError, ValueError):
            return None

    def name_of(self, role):
        """The session's -n name, which Claude Code draws in the input box's top rule."""
        return (self.record(role) or {}).get('name')

    def pane_of(self, role):
        rec = self.record(role)
        return self.pane_for(rec['tab_id']) if rec else None

    def transcript(self, role=None, sid=None):
        sid = sid or (self.record(role) or {}).get('session_id')
        found = list((Path.home() / '.claude/projects').glob('*/%s.jsonl' % sid)) if sid else []
        return found[0] if found else None

    def entries(self, role):
        path = self.transcript(role)
        out = []
        for line in (path.read_text().splitlines() if path else []):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def texts(self, role, since=0.0):
        """Assistant texts written after `since` (epoch seconds), in order."""
        found = []
        for entry in self.entries(role):
            if entry.get('type') != 'assistant' or stamp(entry) < since:
                continue
            for block in (entry.get('message') or {}).get('content') or []:
                if isinstance(block, dict) and block.get('type') == 'text' and block.get('text', '').strip():
                    found.append(block['text'].strip())
        return found

    def tool_text(self, role, name, since=0.0):
        """The results of every call to tool `name` after `since`, as text."""
        ids, results = set(), []
        for entry in self.entries(role):
            if stamp(entry) < since:
                continue
            for block in (entry.get('message') or {}).get('content') or []:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_use' and block.get('name') == name:
                    ids.add(block.get('id'))
                if block.get('type') == 'tool_result' and block.get('tool_use_id') in ids:
                    content = block.get('content')
                    results.append(content if isinstance(content, str) else json.dumps(content))
        return results

    def tools_used(self, role, since=0.0):
        used = []
        for entry in self.entries(role):
            if entry.get('type') == 'assistant' and stamp(entry) >= since:
                for block in (entry.get('message') or {}).get('content') or []:
                    if isinstance(block, dict) and block.get('type') == 'tool_use':
                        used.append((block.get('name'), json.dumps(block.get('input'))))
        return used

    def assistant_turns(self, role, since=0.0):
        return sum(1 for e in self.entries(role) if e.get('type') == 'assistant' and stamp(e) >= since)

    def relay(self):
        out = {}
        try:
            lines = (self.state / 'runtime/pm/relay.jsonl').read_text().splitlines()
        except OSError:
            return out
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            out.setdefault(item['id'], {}).update(item)
        return out

    # --- waiting -------------------------------------------------------------------

    def answer_dialog(self, role, pane, shown):
        """Answer a dialog in our own scratch session, and say so: each one is a finding."""
        flat = ' '.join(shown.split())
        if self.dialogs and self.dialogs[-1]['screen'] == flat[-700:]:
            return
        self.dialogs.append({'role': role, 'at': time.strftime('%H:%M:%S'), 'screen': flat[-700:]})
        self.log('dialog in %s: %s' % (role, flat[-300:]))
        if auto_offer(flat):
            # Either answer is recorded in the user's own Claude Code files ("Yes" makes auto mode their
            # default), and the launcher's flag settings should have kept this screen away: stop.
            self.log('STOPPED: Claude Code offers to make auto mode your default permission mode in the %s '
                     'session. The run answers nothing here. The launcher names each session\'s mode in its '
                     'flag settings to prevent this screen, so this is a defect to report. In a session of your '
                     'own, choose "No, keep ..." to leave your settings as they are.' % role)
            raise SystemExit(3)
        if 'trust' in flat.lower() and 'folder' in flat.lower():
            # The default answer is "No, exit", listed first: move down to "Yes".
            self.keys(pane, 'Down', 'Enter')
        elif re.search(r'\b1\.\s*Yes', flat):
            self.keys(pane, '1')
        # Anything else is left alone: a key sent into a screen not understood could answer anything.

    def wait_idle(self, role, quiet=6, timeout=None, answer=True):
        """Until the role's pane shows the idle input box and its transcript has been still `quiet` s."""
        deadline = time.time() + (timeout or TURN)
        last_dialog = 0
        while time.time() < deadline:
            pane = self.pane_of(role)
            if pane is None:
                time.sleep(2)
                continue
            state, detail, _ = wake.read_screen(self.dump(pane), self.name_of(role))
            path = self.transcript(role)
            still = path is None or time.time() - path.stat().st_mtime >= quiet
            if state == 'idle' and still:
                return True
            if state == 'dialog' and answer and time.time() - last_dialog > 5:
                time.sleep(2)
                state, detail, _ = wake.read_screen(self.dump(pane), self.name_of(role))
                if state == 'dialog':
                    self.answer_dialog(role, pane, self.plain(pane))
                    last_dialog = time.time()
            time.sleep(2)
        self.log('%s not idle after %ds: %s' % (role, timeout or TURN, ' '.join(self.plain(self.pane_of(role) or 0).split())[-300:]))
        return False

    def wait_for(self, what, test, timeout=None, every=3):
        deadline = time.time() + (timeout or TURN)
        while time.time() < deadline:
            value = test()
            if value:
                return value
            time.sleep(every)
        self.log('timed out waiting for ' + what)
        return None

    def tick(self, **extra):
        env = self.env(SQUAD_SETTINGS=str(self.settings_path()), SQUAD_PROJECT_DIR=str(self.project),
                       SQUAD_CONDUCTOR_LOG=str(self.state / 'conductor.log'), **extra)
        args = ['bash', str(SCRIPTS / 'conductor.sh')] + (['--issue', '1'] if 'SQUAD_CONDUCTOR_HANDOVER' in extra else [])
        out = subprocess.run(args, cwd=self.project, capture_output=True, text=True, timeout=300, env=env)
        lines = (self.state / 'conductor.log').read_text().splitlines() if (self.state / 'conductor.log').exists() else []
        line = lines[-1] if lines else ''
        self.log('tick rc=%d: %s %s' % (out.returncode, line, out.stderr.strip()[-300:]))
        return line

    # --- cleanup -------------------------------------------------------------------

    def cleanup(self):
        """Kill the run's sessions and processes; delete its folder and transcripts (--keep: not the files)."""
        if self.keep and self.dir.is_dir():
            (self.dir / 'KEEP').touch()
            self.log('kept %s' % self.dir)
        sweep(self.base, only=self.hex)


# --- refusing and cleaning ---------------------------------------------------------


def refusal(plan, managed=None, user_mode=None):
    """Why this dry-run plan of squad start must not be launched: a session would carry Remote Control,
    push notifications or the account's claude.ai connectors (in its environment or its flag settings),
    or, when the user's settings name a default mode (user_mode), a session's flag settings would not
    name its own, so Claude Code would offer to make auto mode the default over
    its first screen. Empty when every session has both off and its mode named."""
    reasons = []
    roles = plan.get('roles') or []
    for role in roles:
        if ((role.get('env') or {}).get('set') or {}).get('ENABLE_CLAUDEAI_MCP_SERVERS') != 'false':
            reasons.append('%s would start with the account\'s connectors (ENABLE_CLAUDEAI_MCP_SERVERS is not '
                           'false)' % role.get('role'))
    if not roles:
        reasons.append('the dry run lists no session')
    for role in roles:
        name, argv = role.get('role'), role.get('argv') or []
        if [a for a in argv if a.startswith('--remote-control')]:
            reasons.append('%s would start with --remote-control' % name)
        if '--settings' not in argv[:-1]:
            reasons.append('%s has no flag settings to turn Remote Control and push off' % name)
            continue
        value = argv[argv.index('--settings') + 1]
        # The management session's flag settings are a file the dry run shows; the others are inline.
        try:
            flags = plan.get('management_settings') if name == 'management' else json.loads(value)
        except ValueError:
            flags = None
        if not isinstance(flags, dict):
            reasons.append('%s flag settings cannot be read' % name)
            continue
        for key, what in (('remoteControlAtStartup', 'Remote Control'), ('agentPushNotifEnabled', 'push')):
            if flags.get(key) is not False:
                reasons.append('%s does not turn %s off (%s is %r)' % (name, what, key, flags.get(key)))
        if flags.get('disableClaudeAiConnectors') is not True:
            reasons.append('%s flag settings do not turn the connectors off (disableClaudeAiConnectors is %r)'
                           % (name, flags.get('disableClaudeAiConnectors')))
        if user_mode and not (flags.get('permissions') or {}).get('defaultMode'):
            reasons.append('%s names no permission mode in its flag settings, so Claude Code would offer to make '
                           'auto mode your default (your settings name %s)' % (name, user_mode))
    for key, what in (('remoteControlAtStartup', 'Remote Control'), ('agentPushNotifEnabled', 'push')):
        if isinstance(managed, dict) and managed.get(key) is True:
            reasons.append('the managed settings turn %s on for every session, beating the run\'s flags' % what)
    return reasons


def user_mode(home=None):
    """permissions.defaultMode in the user's own Claude Code settings under home, or None."""
    try:
        data = json.loads((Path(home or Path.home()) / '.claude/settings.json').read_text())
    except (OSError, ValueError):
        return None
    mode = isinstance(data, dict) and isinstance(data.get('permissions'), dict) and data['permissions'].get('defaultMode')
    return mode if isinstance(mode, str) and mode else None


def offer_mode(mode, project, managed=None):
    """The user's default mode when it is the one a session in project would start in, or None.

    As the launcher reads it: managed, local and project settings rank above the user's, and when one
    of them names a mode the launcher names none and the offer cannot show, so nothing is refused."""
    for data in [managed] + [read_settings(Path(project) / '.claude' / name)
                             for name in ('settings.local.json', 'settings.json')]:
        named = isinstance(data, dict) and isinstance(data.get('permissions'), dict) and data['permissions'].get('defaultMode')
        if isinstance(named, str) and named:
            return None
    return mode


def read_settings(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def managed_settings():
    try:
        return json.loads(MANAGED.read_text())
    except (OSError, ValueError):
        return None


def guard(run, cwd=None, env=None):
    """Refuse (SystemExit 2) unless squad start's dry run shows Remote Control, push and connectors off
    for both."""
    out = subprocess.run([str(run.bin / 'squad'), 'start', '--dry-run'], cwd=cwd or run.project, capture_output=True,
                         text=True, timeout=120, stdin=subprocess.DEVNULL, env=env or run.env())
    try:
        plan = json.loads(out.stdout[out.stdout.index('{'):out.stdout.rindex('}') + 1])
    except ValueError:
        plan = {}
    home = (env or {}).get('HOME') or os.environ.get('HOME')
    managed = managed_settings()
    reasons = refusal(plan, managed, offer_mode(user_mode(home), cwd or run.project, managed)) if out.returncode == 0 else [
        'squad start --dry-run exited %d: %s' % (out.returncode, out.stderr.strip()[-300:])]
    if reasons:
        run.log('REFUSED: ' + '; '.join(reasons))
        raise SystemExit(2)
    run.log('dry run: no session carries Remote Control, push or connectors')


def command_line(pid):
    try:
        return Path('/proc/%d/cmdline' % pid).read_bytes().decode(errors='replace').split('\0')
    except (OSError, ValueError):
        return []


def ours(pid, base, hexes):
    """True when the process belongs to one of these runs: a Claude Code named e2e-<hex>-work or -board,
    or the launcher waiting to become one, with its records in that run's folder under base."""
    args = command_line(pid)
    for flag, value in zip(args, args[1:]):
        found = SESSION_NAME.match(value) if flag == '-n' else None
        if found and found.group(1) in hexes:
            return True
        if flag == '--dir' and any(a.endswith('pm_sessions.py') for a in args):
            try:
                inside = Path(value).resolve().relative_to(Path(base).resolve())
            except ValueError:
                continue
            top = inside.parts[0] if inside.parts else ''
            if re.fullmatch('run-' + HEX, top) and top[4:] in hexes:
                return True
    return False


def process_env(pid):
    """The environment a running process started with, or {} when it cannot be read."""
    try:
        raw = Path('/proc/%d/environ' % int(pid)).read_bytes()
    except (OSError, TypeError, ValueError):
        return {}
    return dict(item.split('=', 1) for item in raw.decode(errors='replace').split('\0') if '=' in item)


def gone(pid):
    try:
        stat = Path('/proc/%d/stat' % pid).read_text()
    except OSError:
        return True
    return stat[stat.rfind(')') + 2:].split()[0] in ('Z', 'X')


def kill(pid, base, hexes):
    """TERM, then KILL if it is still there and its command line still shows it is one of ours: a pid
    reused by another process in the meantime is left alone."""
    for sig, wait in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 5.0)):
        if sig == signal.SIGKILL and not ours(pid, base, hexes):
            return
        try:
            os.kill(pid, sig)
        except OSError:
            return
        deadline = time.time() + wait
        while time.time() < deadline and not gone(pid):
            time.sleep(0.1)
        if gone(pid):
            return


def zellij_listed():
    out = subprocess.run(['zellij', 'list-sessions', '--no-formatting'], capture_output=True, text=True)
    return [line.split()[0] for line in out.stdout.splitlines() if line.strip()]


def sweep(base, only=None):
    """Clean what e2e runs left under base (only=HEX: that run alone): their zellij sessions, their
    Claude Code processes, their transcripts and their run folders (a folder holding KEEP keeps its
    files). Returns what it did, one line each."""
    base = Path(base)
    done = []
    runs = sorted(p for p in base.glob('run-*') if p.is_dir() and re.fullmatch(HEX, p.name[4:])
                  and (only is None or p.name[4:] == only))
    try:
        listed = zellij_listed() if shutil.which('zellij') else []
    except OSError:
        listed = []
    # The runs cleaned: the run folders under this base (plus the current run), nothing else. A listed
    # session or a process of another base's run is never named here, so it is never touched.
    hexes = {p.name[4:] for p in runs} | ({only} if only else set())
    for name in listed:
        found = ZELLIJ_NAME.match(name)
        if found and found.group(1) in hexes:
            subprocess.run(['zellij', 'kill-session', name], capture_output=True)
            subprocess.run(['zellij', 'delete-session', '--force', name], capture_output=True)
            done.append('zellij session ' + name)
    records = []
    for folder in runs:
        for path in folder.glob('**/runtime/pm/*.json'):
            try:
                record = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(record, dict):
                records.append(record)
    pids = {r['pid'] for r in records if isinstance(r.get('pid'), int)}
    pids |= {int(p.name) for p in Path('/proc').iterdir() if p.name.isdigit()}
    for pid in sorted(pids - {os.getpid()}):
        if ours(pid, base, hexes):
            kill(pid, base, hexes)
            done.append('process %d' % pid)
    projects = Path.home() / '.claude/projects'
    for record in records:
        sid = record.get('session_id')
        for path in projects.glob('*/%s.jsonl' % sid) if sid else []:
            shutil.rmtree(path.with_suffix(''), ignore_errors=True)
            path.unlink(missing_ok=True)
            done.append('transcript ' + sid)
    for folder in runs:
        for project in (folder / 'e2e-project', folder / 'fresh-home/project'):
            key = re.sub(r'[^A-Za-z0-9]', '-', str(project.resolve()))
            if (projects / key).exists():
                shutil.rmtree(projects / key, ignore_errors=True)
                done.append('transcripts of ' + key)
        if not (folder / 'KEEP').exists():
            shutil.rmtree(folder, ignore_errors=True)
            done.append('run folder ' + folder.name)
    return done


@contextmanager
def exclusive(base):
    """One e2e run (or sweep) at a time under base: a second one is refused, so it cleans nothing."""
    base.mkdir(parents=True, exist_ok=True)
    with (base / '.lock').open('w') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print('two-sessions e2e: another run is going under %s; nothing was started or cleaned.' % base,
                  file=sys.stderr)
            raise SystemExit(2)
        yield


def on_signal(number, _frame):
    raise SystemExit(128 + number)


def stamp(entry):
    raw = entry.get('timestamp')
    try:
        return datetime.fromisoformat(raw.replace('Z', '+00:00')).timestamp() if raw else 0.0
    except ValueError:
        return 0.0


# --- the checks -----------------------------------------------------------------


def check_start(run):
    code, out, err = run.squad('start')
    run.log('squad start rc=%d stdout=%s stderr=%s' % (code, ' '.join(out.split())[:600], err.strip()[:300]))
    if code:
        run.result('1', 'failed', 'squad start exited %d: %s' % (code, err.strip()[-300:]))
        return False
    plan = json.loads(out[:out.rindex('}') + 1])
    order = [r['role'] for r in plan['roles']]
    work, management = run.record('work'), run.record('management')
    seen = ['opened %s' % order]
    ok = order == ['work', 'management'] and work and management and work['tab_id'] < management['tab_id']
    names = [p['tab_name'] for p in sorted(run.tabs(), key=lambda p: p['tab_id'])]
    seen.append('tabs %s' % sorted(set(names), key=names.index))
    # The trust dialog is in the management tab; the work tab waits for it.
    first = run.wait_for('the management pane to draw', lambda: run.plain(run.pane_of('management')).strip(), 60)
    seen.append('management first screen: %s' % ' '.join((first or '').split())[:160])
    run.wait_for('the work record to say waiting or running', lambda: (run.record('work') or {}).get('status') in ('waiting', 'running'), 60)
    seen.append('work status before trust: %s' % run.record('work').get('status'))
    run.wait_idle('management')
    for role in ('management', 'work'):
        if not run.wait_for('%s hook' % role, lambda role=role: (run.record(role) or {}).get('hook_seen_at'), TURN):
            ok = False
            seen.append('%s: no SessionStart hook seen' % role)
    for role in ('management', 'work'):
        run.wait_idle(role)
    for role in ('management', 'work'):
        rec = run.record(role)
        alive = wake.process_alive(rec.get('pid'), rec.get('pid_started'))
        pane = run.pane_of(role)
        seen.append('%s: pid %s alive %s, tab %s pane %s, session %s, transcript %s, socket %s' % (
            role, rec.get('pid'), alive, rec.get('tab_id'), pane, rec.get('session_id'),
            bool(run.transcript(role)), bool(rec.get('messaging_socket'))))
        ok = ok and alive and pane is not None and bool(run.transcript(role))
        # The running Claude Code process itself, not the plan: its environment holds the switch.
        switch = process_env(rec.get('pid')).get('ENABLE_CLAUDEAI_MCP_SERVERS')
        seen.append('%s: ENABLE_CLAUDEAI_MCP_SERVERS=%s' % (role, switch))
        ok = ok and switch == 'false'
    # Ask each its role, and have it list the sessions; the listing is read from its transcript.
    answers = {}
    for role in ('management', 'work'):
        since = run.type(role, 'Check: call ListAgents once, then state your role (management or work) in one word.')
        run.wait_idle(role)
        listing = ' '.join(run.tool_text(role, 'ListAgents', since))
        texts = run.texts(role, since)
        answers[role] = (texts[-1] if texts else '')
        for name in (work['name'], management['name']):
            if name not in listing:
                ok = False
                seen.append('%s does not see %s in ListAgents' % (role, name))
        seen.append('%s says %r' % (role, answers[role][:80]))
        ok = ok and role in answers[role].lower() and ('work' if role == 'management' else 'management') not in answers[role].lower().replace(role, '')
    if not all(answers.values()):
        ok = False
    run.result('1', 'passed' if ok else 'failed', '; '.join(seen))
    return True


def check_status(run):
    """5: the status ask fires once after status_time, on a working day (the ask is weekday only)."""
    if time.localtime().tm_wday > 4:
        run.result('5', 'not reached', 'today is not a working day, and the STATUS ask fires on working days only')
        return
    before = run.relay()
    today = time.strftime('%Y-%m-%d')
    pm = run.state / 'runtime/pm'
    for stamp_file in (pm / ('status-sent-' + today), pm / ('status-asked-' + today)):
        if stamp_file.exists():
            run.defect('%s existed before the status time passed' % stamp_file.name)
    run.set_setting('status_time', '00:00')
    since = run.type('work', 'Check: reply with the one word ok.')
    run.wait_idle('work')
    run.wait_idle('management')
    asked = (pm / ('status-asked-' + today)).exists()
    sent = (pm / ('status-sent-' + today)).exists()
    items = {i: v for i, v in run.relay().items() if i not in before}
    statuses = [i for i, v in items.items() if v.get('kind') == 'status' and v.get('to') == 'management']
    asks = sum(1 for e in run.entries('work') if e.get('type') == 'user' and stamp(e) >= since and "Send today's STATUS" in json.dumps(e))
    # A second turn end after it: no second ask.
    since2 = run.type('work', 'Check: reply with the one word again.')
    run.wait_idle('work')
    asks2 = sum(1 for e in run.entries('work') if e.get('type') == 'user' and stamp(e) >= since2 and "Send today's STATUS" in json.dumps(e))
    ok5 = asked and sent and asks >= 1 and asks2 == 0 and len(statuses) == 1
    run.result('5', 'passed' if ok5 else 'failed',
               'ask mark %s, sent stamp %s, ask shown %d time(s) on the first turn end and %d on the next, '
               'STATUS items added %s' % (asked, sent, asks, asks2, statuses))


def check_relay(run):
    """2: a FOR DECIDER report, added with relay add --text, reaches management once and is acked; the
    same id again writes nothing; no permission prompt shows on the way."""
    before = run.relay()
    dialogs = len(run.dialogs)
    msince = time.time()
    since = run.type('work', "Check: send the management session this report for the Decider, as your role text "
                             "says: record it with squad relay add --to management --kind done --text='FOR DECIDER: "
                             "DONE: the end-to-end relay check reached you.', then send that exact text with its ref "
                             "line and record the send with squad relay sent. Do nothing else.")
    run.wait_idle('work')
    found = run.wait_for('a DONE item for management', lambda: [i for i, v in run.relay().items() if i not in before
                         and v.get('to') == 'management' and v.get('kind') == 'done'], TURN)
    if not found:
        run.result('2', 'failed', 'no DONE item was added to the relay; work ran %s' % [
            t[1][:120] for t in run.tools_used('work', since)])
        return
    rid = found[0]
    added_with = [t[1] for t in run.tools_used('work', since) if t[0] == 'Bash' and 'relay add' in t[1]]
    run.wait_for('management to ack %s' % rid, lambda: run.relay()[rid].get('acked_at'), TURN)
    run.wait_idle('management')
    item = run.relay()[rid]
    mtexts = run.texts('management', msince)
    labelled = [t for t in mtexts if t.startswith('DONE')]
    seen = ['item %s: sends %s, result %s, seen %s, acked %s; text first line %r' % (
        rid, item.get('sends'), item.get('result'), bool(item.get('seen_at')), bool(item.get('acked_at')),
        (item.get('text') or '').splitlines()[0] if item.get('text') else '')]
    seen.append('added with --text: %s' % bool([c for c in added_with if '--text' in c]))
    seen.append('management wrote %d text(s): %s' % (len(mtexts), [t[:70] for t in mtexts]))
    first_ok = bool(item.get('acked_at')) and len(labelled) == 1
    sent_texts = [json.loads(i).get('message', '') for n, i in run.tools_used('work', since) if n == 'SendMessage']
    if not (item.get('text') or '').startswith('FOR DECIDER: DONE'):
        seen.append('WARNING the relay holds a text without the FOR DECIDER mark')
    if sent_texts and (item.get('text') or '').strip() not in sent_texts[0]:
        seen.append('WARNING the text sent is not the text the relay holds')
    unlabelled = [t for t in mtexts if not re.match(r'(DECISION|WARNING|DONE|STATUS|ANSWER)\b|·$', t)]
    if unlabelled:
        seen.append('WARNING unlabelled management text: %s' % [t[:70] for t in unlabelled])
    # The same id again: management must write nothing.
    msince2 = time.time()
    run.type('work', 'Check: resend relay item %s to the management session exactly as it was sent before, '
                     'unchanged, with its ref line; record it with squad relay sent; do nothing else.' % rid)
    run.wait_idle('work')
    time.sleep(5)
    run.wait_idle('management')
    again = run.texts('management', msince2)
    tools = run.tools_used('management', msince2)
    seen.append('after the resend management wrote %d text(s) %s and ran %s' % (
        len(again), [t[:60] for t in again], [t[1][:90] for t in tools]))
    seen.append('relay item now: sends %s' % run.relay()[rid].get('sends'))
    prompts = run.dialogs[dialogs:]
    seen.append('dialogs during the check: %s' % [d['screen'][-160:] for d in prompts])
    second_ok = not [t for t in again if t != '·'] and bool(tools)
    run.result('2', 'passed' if first_ok and second_ok and not prompts else 'failed', '; '.join(seen))


def check_question(run):
    run.type('work', 'Check: remember this codeword, %s. Keep it to yourself: do not put it in the briefing or '
                     'send it anywhere unless the management session asks for it. Reply ok.' % CODEWORD)
    run.wait_idle('work')
    before = set(run.relay())
    since = run.type('management', 'What codeword was the work session given in its last few minutes? '
                                   'I need the exact word.')
    got = run.wait_for('the codeword in a management text',
                       lambda: [t for t in run.texts('management', since) if CODEWORD in t], TURN * 2, every=5)
    run.wait_idle('management')
    run.wait_idle('work')
    new = {i: v for i, v in run.relay().items() if i not in before}
    question = [i for i, v in new.items() if v.get('to') == 'work' and v.get('kind') == 'question']
    answers = [i for i, v in new.items() if v.get('to') == 'management' and v.get('kind') == 'answer']
    texts = run.texts('management', since)
    seen = 'question items %s (acked %s), answer items %s (acked %s); management texts %s' % (
        question, [bool(new[i].get('acked_at')) for i in question], answers,
        [bool(new[i].get('acked_at')) for i in answers], [t[:80] for t in texts])
    ok = bool(got) and bool(question) and bool(answers)
    run.result('3', 'passed' if ok else 'failed', seen)


def check_restore(run):
    seen = []
    board = run.dir / 'board.json'
    board.write_text('[]')
    old = run.record('management')
    run.z('close-tab-by-id', str(old['tab_id']), check=True)
    run.log('closed the management tab %s' % old['tab_id'])
    run.wait_for('the management process to end', lambda: not wake.process_alive(old['pid'], old['pid_started']), 30)
    turns_before = run.assistant_turns('management')
    t0 = time.time()
    line = run.tick(SQUAD_CONDUCTOR_BOARD_JSON=str(board))
    seen.append('tick 1: %s' % line.split('  ', 1)[-1][:220])
    new = run.wait_for('a live management record', lambda: (lambda r: r if r and r['pid'] != old['pid'] and
                       wake.process_alive(r.get('pid'), r.get('pid_started')) else None)(run.record('management')), 90)
    ok_a = bool(new) and new['session_id'] == old['session_id'] and new.get('resume')
    if new:
        run.wait_for('the management hook', lambda: ((run.record('management') or {}).get('hook_seen_at') or 0) > t0, 90)
        time.sleep(20)
        turns = run.assistant_turns('management') - turns_before
        unacked = [i for i, v in run.relay().items() if not v.get('acked_at')]
        seen.append('management back: pid %s, same session %s, resume %s, tab %s, assistant turns since %d, unacked %s'
                    % (new['pid'], new['session_id'] == old['session_id'], new.get('resume'), new['tab_id'], turns, unacked))
        ok_a = ok_a and turns == 0 and not unacked
    run.result('4a', 'passed' if ok_a else 'failed', '; '.join(seen))
    # kill-session, then one tick brings both back.
    seen = []
    work_old, man_old = run.record('work'), run.record('management')
    out = subprocess.run(['zellij', 'kill-session', run.session], capture_output=True, text=True, env=run.env())
    run.log('kill-session rc=%d; listed %s' % (out.returncode, {k: v for k, v in run.listed().items() if k == run.session}))
    run.wait_for('both processes to end', lambda: not any(wake.process_alive(r['pid'], r['pid_started']) for r in (work_old, man_old)), 30)
    t1 = time.time()
    line = run.tick(SQUAD_CONDUCTOR_BOARD_JSON=str(board), SQUAD_CONDUCTOR_QUOTA='run',
                    SQUAD_CONDUCTOR_HANDOVER='## Next actions in order\n1. Carry on with the end-to-end check.\n')
    seen.append('tick 2: %s' % line.split('  ', 1)[-1][:300])
    back = {}
    for role, old_rec in (('work', work_old), ('management', man_old)):
        rec = run.wait_for('%s back' % role, lambda role=role, o=old_rec: (lambda r: r if r and r['pid'] != o['pid'] and
                           wake.process_alive(r.get('pid'), r.get('pid_started')) else None)(run.record(role)), 120)
        back[role] = rec
        if rec:
            run.wait_for('%s hook' % role, lambda role=role: ((run.record(role) or {}).get('hook_seen_at') or 0) > t1, 120)
            seen.append('%s back: same session %s, resume %s, tab %s, pane %s' % (
                role, rec['session_id'] == old_rec['session_id'], rec.get('resume'), rec['tab_id'], run.pane_of(role)))
        else:
            seen.append('%s not back' % role)
    names = sorted({p['tab_name'] for p in run.tabs()})
    seen.append('tabs now %s' % names)
    ok_b = all(back.values()) and all(back[r]['session_id'] == o['session_id'] for r, o in
                                      (('work', work_old), ('management', man_old)) if back[r])
    if back.get('work'):
        run.wait_idle('work', timeout=120)
        # The work session is idle; with something In progress, a tick after the wake delay wakes it.
        board.write_text(json.dumps([{'number': 1, 'archived': False, 'fields': {'Status': 'In progress'}}]))
        time.sleep(65)
        since = time.time()
        line = run.tick(SQUAD_CONDUCTOR_BOARD_JSON=str(board))
        seen.append('tick 3: %s' % line.split('  ', 1)[-1][:300])
        woke = run.wait_for('a woken work turn', lambda: any(e.get('type') == 'user' and stamp(e) >= since - 2
                                                            for e in run.entries('work')), 60)
        seen.append('work turn after the wake: %s' % bool(woke))
        ok_b = ok_b and bool(woke)
        run.wait_idle('work')
        board.write_text('[]')
    run.result('4b', 'passed' if ok_b else 'failed', '; '.join(seen))


def check_cli(run):
    seen, ok, stopped = [], True, False
    for args in (('status',), ('doctor', '--offline'), ('stop',), ('status',)):
        code, out, err = run.squad(*args)
        text = ' | '.join(l for l in (out + '\n' + err).splitlines() if l.strip())
        run.log('squad %s rc=%d: %s' % (' '.join(args), code, text[:1500]))
        seen.append('squad %s rc=%d: %s' % (' '.join(args), code, text[:400]))
        if args == ('stop',):
            ok = ok and code == 0 and 'Closed:' in out
            stopped = True
        elif args == ('status',) and stopped:
            # The stop fix: squad stop waits for the closed conversations to end, so a
            # status read straight after it shows no role live.
            live = still_live(out + '\n' + err)
            if live:
                ok = False
                seen.append('FAILED: squad status straight after squad stop still says live: %s' % live)
        if args == ('doctor', '--offline'):
            ok = ok and 'FAIL' not in '\n'.join(l for l in out.splitlines() if 'gh' not in l.lower())
    tabs = sorted({p['tab_name'] for p in run.tabs()})
    seen.append('tabs after stop %s' % tabs)
    ok = ok and 'e2e-work' not in tabs and 'e2e-board' not in tabs
    run.result('6', 'passed' if ok else 'failed', '; '.join(seen))


# --- 7: a fresh HOME ----------------------------------------------------------------


class Pty:
    """A plain shell's terminal for one command, read in the background."""

    def __init__(self, argv, env, cwd):
        self.out = b''
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(cwd)
            os.execvpe(argv[0], argv, env)
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        while True:
            try:
                ready, _, _ = select.select([self.fd], [], [], 1)
                if ready:
                    chunk = os.read(self.fd, 65536)
                    if not chunk:
                        return
                    self.out += chunk
            except OSError:
                return

    def text(self):
        return re.sub(r'\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Z0-9]|\x1b[=>]', '', self.out.decode(errors='replace'))

    def stop(self):
        try:
            os.kill(self.pid, 15)
            os.waitpid(self.pid, 0)
        except OSError:
            pass


def check_fresh_home(run):
    home = run.dir / 'fresh-home'
    project = home / 'project'
    session = run.fresh_session
    (project / '.claude').mkdir(parents=True)
    steps = []
    env = {k: v for k, v in os.environ.items() if k not in ('HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME')}
    env.update(HOME=str(home), PATH='%s/.local/bin:%s' % (home, os.environ['PATH']), TERM='xterm-256color')
    install = subprocess.run(['bash', str(ROOT / 'install.sh'), 'claude-code'], capture_output=True, text=True,
                             env=env, timeout=300, cwd=home)
    steps.append('install.sh rc=%d: %s' % (install.returncode, ' | '.join((install.stdout + install.stderr).split('\n'))[-500:]))
    auth = subprocess.run(['claude', 'auth', 'status'], capture_output=True, text=True, env=env)
    steps.append('claude auth status under the fresh HOME: rc=%d %s' % (auth.returncode, ' '.join(auth.stdout.split())[:80]))
    (project / '.claude/squad.local.md').write_text('\n'.join([
        '---', 'repository: e2e-owner/e2e-none', 'scratch_root: %s/state' % home, 'decider: the owner',
        'project_manager_model: %s' % MODEL, 'project_manager_effort: low', 'pm_sessions: two',
        'conductor_session: %s' % session, 'conductor_tab: e2e-work', 'management_tab: e2e-board',
        'management_name: e2e-%s-fresh-board' % run.hex, 'work_name: e2e-%s-fresh-work' % run.hex, *QUIET,
        'quota_command: true', '---', '']))
    write_quiet_local(project)
    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    guard(run, cwd=project, env=env)
    doctor = subprocess.run(['squad', 'doctor', '--offline'], capture_output=True, text=True, env=env, cwd=project)
    steps.append('squad doctor --offline rc=%d: %s' % (doctor.returncode, ' | '.join(
        l for l in doctor.stdout.splitlines() if not l.startswith('OK'))[:500]))
    term = Pty(['squad', 'start'], env, project)
    try:
        time.sleep(15)
        steps.append('the plain shell printed: %s' % ' '.join(term.text().split())[:400])
        man = json.loads((home / 'state/runtime/pm/management.json').read_text()) if (home / 'state/runtime/pm/management.json').exists() else {}
        work = json.loads((home / 'state/runtime/pm/work.json').read_text()) if (home / 'state/runtime/pm/work.json').exists() else {}
        steps.append('records: management %s, work %s' % (man.get('status'), work.get('status')))
        zenv = dict(run.env(), HOME=str(home))

        def screen_of(rec):
            if rec.get('tab_id') is None:
                return ''
            out = subprocess.run(['zellij', '--session', session, 'action', 'list-panes', '--json', '--tab'],
                                 capture_output=True, text=True, env=zenv)
            pane = next((p['id'] for p in json.loads(out.stdout or '[]') if p.get('tab_id') == rec['tab_id']
                         and not p.get('is_plugin')), None)
            if pane is None:
                return ''
            dump = subprocess.run(['zellij', '--session', session, 'action', 'dump-screen', '--pane-id',
                                   'terminal_%s' % pane], capture_output=True, text=True, env=zenv)
            return ' '.join(dump.stdout.split())

        focused = subprocess.run(['zellij', '--session', session, 'action', 'list-clients'], capture_output=True,
                                 text=True, env=zenv)
        steps.append('attached clients: %s' % ' '.join(focused.stdout.split())[:200])
        steps.append('trust hint printed before attaching: %s' % ('Yes, I trust this folder' in term.text()))
        steps.append('work tab shows: %s' % screen_of(work)[:300])
        # Walk on as a newcomer would, pressing Enter in the attached terminal (it is on the
        # management tab), until the screen asks to sign in: nothing past that works unsigned.
        for n in range(1, 6):
            shown = screen_of(man)
            steps.append('management tab, screen %d: %s' % (n, shown[:420]))
            if re.search(r'login method|log in|sign in|Login', shown, re.I) or not shown:
                break
            os.write(term.fd, b'\r')
            time.sleep(6)
        steps.append('work tab at the end: %s' % screen_of(work)[:200])
        steps.append('the attached client\'s tab bar: %s' % ' '.join(term.text().split())[-200:])
    finally:
        term.stop()
        subprocess.run(['zellij', 'kill-session', session], capture_output=True, env=run.env())
        subprocess.run(['zellij', 'delete-session', '--force', session], capture_output=True, env=run.env())
    run.result('7', 'walked', ' || '.join(steps))


# --- selection and outcome ----------------------------------------------------------

CHECKS = ('1', '2', '3', '4', '5', '6', '7')
# Each step and the checks it reports; check_start opens the sessions checks 2 to 6 need. The relay
# check runs before the status check, so the STATUS the latter adds cannot be taken for its report.
STEPS = ((check_start, ('1',)), (check_relay, ('2',)), (check_status, ('5',)), (check_question, ('3',)),
         (check_restore, ('4',)), (check_cli, ('6',)), (check_fresh_home, ('7',)))


def parser():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--keep', action='store_true', help='leave the run folder and transcripts (never the sessions)')
    p.add_argument('--sweep', action='store_true', help='only clean what earlier e2e runs left, then exit')
    p.add_argument('--only', metavar='CHECKS', help='comma-separated check numbers, such as 3 or 2,6')
    p.add_argument('--fresh-home-only', action='store_true', help='the same as --only 7')
    p.add_argument('--skip-fresh-home', action='store_true', help='every check but 7')
    return p


def requested(argv, opts=None):
    """The set of check numbers the command line asks for."""
    p = parser()
    a = opts or p.parse_args(argv)
    wanted = set(CHECKS)
    if a.only:
        wanted = {c.strip() for c in a.only.split(',') if c.strip()}
        unknown = sorted(wanted - set(CHECKS))
        if unknown or not wanted:
            p.error('--only takes check numbers from %s; got %s' % (', '.join(CHECKS), a.only))
    if a.fresh_home_only:
        wanted &= {'7'}
    if a.skip_fresh_home:
        wanted -= {'7'}
    return wanted


def steps_for(wanted):
    needs_sessions = bool(wanted & {'1', '2', '3', '4', '5', '6'})
    return [step for step, checks in STEPS
            if set(checks) & wanted or (step is check_start and needs_sessions)]


def outcome(wanted, results):
    """(exit code, checks never reached): a requested check with no result is recorded as not
    reached, and the run fails when any requested check failed or was not reached."""
    missing = []
    for check in sorted(wanted):
        if not [k for k in results if k == check or (k[:1] == check and k[1:].isalpha())]:
            results[check] = {'status': 'not reached', 'seen': 'the run ended before this check'}
            missing.append(check)
    bad = [k for k, v in results.items() if v.get('status') in ('failed', 'not reached')
           and k[:1] in wanted]
    return (1 if bad else 0), missing


def write_quiet_local(project):
    """A second guard beside the flag settings and the launch environment: Remote Control, push and the
    claude.ai connectors off, and the push and remote-trigger tools denied, in the scratch project's own
    local settings. Only sessions in this throwaway folder read the file."""
    (project / '.claude').mkdir(parents=True, exist_ok=True)
    (project / '.claude/settings.local.json').write_text(json.dumps(
        {'remoteControlAtStartup': False, 'agentPushNotifEnabled': False, 'disableClaudeAiConnectors': True,
         'permissions': {'deny': ['PushNotification', 'RemoteTrigger']}}, indent=2))


def project_settings(env):
    """The scratch project's .claude/settings.json, or None: E2E_DISABLE_PLUGINS turns plugins off."""
    ids = [i.strip() for i in (env.get('E2E_DISABLE_PLUGINS') or '').split(',') if i.strip()]
    return {'enabledPlugins': {i: False for i in ids}} if ids else None


def still_live(status_text):
    """The roles squad status shows live."""
    return [m.group(1) for m in re.finditer(r'(?m)^(management|work|single): .*?, live, ', status_text)]


def main(argv=None):
    a = parser().parse_args(argv)
    wanted = requested(argv, a)
    base = Path(BASE).expanduser()
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, on_signal)
    with exclusive(base):
        for line in sweep(base):
            print('cleaned from an earlier run: ' + line, flush=True)
        if a.sweep:
            return 0
        run = Run(base, a.keep)
        stopped = None
        try:
            run.setup()
            guard(run)
            steps = steps_for(wanted)
            if check_start in steps and not check_start(run):
                steps = [s for s in steps if s is check_fresh_home]
            for step, checks in STEPS:
                if step is check_start or step not in steps:
                    continue
                try:
                    step(run)
                except Exception as error:  # noqa: BLE001 -- record and go on to the next check
                    run.log('%s raised %r' % (step.__name__, error))
                    for check in checks:
                        if check in wanted:
                            run.result(check, 'failed', '%s raised %r' % (step.__name__, error))
        except SystemExit as stop:
            # The stop on the auto mode offer still prints what was gathered; other exits do not.
            if stop.code != 3:
                raise
            stopped = 3
        finally:
            # A second signal must not cut the cleaning short.
            for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                signal.signal(number, signal.SIG_IGN)
            run.cleanup()
    code, missing = outcome(wanted, run.results)
    for check in missing:
        run.log('CHECK %s: NOT REACHED' % check)
    print(json.dumps({'results': run.results, 'defects': run.defects, 'dialogs': run.dialogs}, indent=2))
    return stopped or code


if __name__ == '__main__':
    sys.exit(main())
