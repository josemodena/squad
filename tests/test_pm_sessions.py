"""The Project Manager launcher (Claude Code): records, reconciliation, the runner and the hook.

Fake `zellij` and `claude` on PATH log their argv and answer from a small state
file. No real model and no real zellij session are touched.
"""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'plugins/claude-code/squad'
sys.path.insert(0, str(PLUGIN / 'scripts'))
import coordinator  # noqa: E402
import meeting  # noqa: E402
import pm_sessions as pm  # noqa: E402

FAKE_ZELLIJ = r'''
import json, os, sys
args = sys.argv[1:]
with open(os.environ['FAKE_LOG'], 'a') as f:
    f.write(json.dumps(['zellij'] + args) + '\n')
path = os.environ['FAKE_ZELLIJ_STATE']
st = json.load(open(path))
def save():
    json.dump(st, open(path, 'w'))
if args[:1] == ['list-sessions']:
    if st.get('list_fail'):
        st['list_fail'] -= 1
        save()
        print(os.environ.get('FAKE_LIST_FAIL', ''), file=sys.stderr)
        sys.exit(1)
    for n, s in st['sessions'].items():
        print(n + ' [Created 1h ago]' + (' (EXITED - attach to resurrect)' if s.get('exited') else ''))
    if not st['sessions']:
        # zellij 0.44.3, verified: no session at all is exit 1 with this line on stderr.
        print('No active zellij sessions found.', file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
if args[:2] == ['attach', '--create-background']:
    fresh = json.loads(os.environ.get('FAKE_NEW_SESSION') or '[{"id": 0, "name": "Tab #1", "pane": 0}]')
    s = st['sessions'].setdefault(args[2], {'tabs': fresh, 'clients': []})
    if s.get('exited') and os.environ.get('FAKE_RESTORE_DELAY'):
        s['hidden_reads'] = int(os.environ['FAKE_RESTORE_DELAY'])
    s['exited'] = False
    save()
    sys.exit(0)
if args[:2] == ['action', 'new-tab'] and '--help' in args:
    print('USAGE: zellij action new-tab [OPTIONS] [-- <INITIAL_COMMAND>...]')
    sys.exit(0)
if len(args) < 4 or args[0] != '--session' or args[2] != 'action':
    sys.exit(2)
s = st['sessions'].get(args[1])
if s is None or s.get('exited'):
    print('There is no active session!', file=sys.stderr)
    sys.exit(1)
cmd, rest = args[3], args[4:]
if cmd == 'list-panes' and s.get('hidden_reads'):
    s['hidden_reads'] -= 1
    save()
    print(json.dumps([{'id': 0, 'is_plugin': False, 'tab_id': 0, 'tab_name': 'Tab #1'}]))
elif cmd == 'list-panes':
    panes = [{'id': pane, 'is_plugin': False, 'tab_id': t['id'], 'tab_name': t['name'],
              'terminal_command': ' '.join(t['command']) if t.get('command') else None,
              'exited': bool(t.get('exited'))}
             for t in s['tabs'] for pane in [t['pane']] + t.get('more_panes', [])]
    panes += [{'id': 0, 'is_plugin': True, 'tab_id': t['id'], 'tab_name': t['name']} for t in s['tabs'][:1]]
    print(json.dumps(panes))
elif cmd == 'list-clients':
    print('CLIENT_ID ZELLIJ_PANE_ID RUNNING_COMMAND')
    for c in s['clients']:
        print('%s terminal_%s bash' % (c['id'], c['pane']))
elif cmd == 'new-tab':
    tid = st['next']
    st['next'] += 1
    command = rest[rest.index('--') + 1:] if '--' in rest else []
    seen = None
    if '--dir' in command:
        record = os.path.join(command[command.index('--dir') + 1], command[command.index('_run') + 1] + '.json')
        seen = json.load(open(record)) if os.path.exists(record) else None
    s['tabs'].append({'id': tid, 'name': rest[rest.index('--name') + 1], 'pane': tid + 100,
                      'command': command, 'seen_record': seen})
    if os.environ.get('FAKE_SPLIT_FIRST_TAB'):
        s['tabs'][0].setdefault('more_panes', []).append(tid + 900)
    for c in s['clients']:
        c['pane'] = tid + 100
    save()
    if not os.environ.get('FAKE_NEWTAB_SILENT'):
        print(tid)
elif cmd == 'close-tab-by-id':
    s['tabs'] = [t for t in s['tabs'] if str(t['id']) != rest[0]]
    save()
elif cmd == 'go-to-tab-name':
    found = [t for t in s['tabs'] if t['name'] == rest[0]]
    if found:
        for c in s['clients']:
            c['pane'] = found[0]['pane']
    save()
elif cmd == 'query-tab-names':
    print('\n'.join(t['name'] for t in s['tabs']))
'''

FAKE_CLAUDE = r'''
import json, os, sys
if '--version' in sys.argv:
    print(os.environ.get('FAKE_CLAUDE_VERSION', '2.1.336 (Claude Code)'))
    sys.exit(0)
with open(os.environ['FAKE_LOG'], 'a') as f:
    f.write(json.dumps(['claude'] + sys.argv[1:]) + '\n')
'''


def own_start():
    stat = Path('/proc/self/stat').read_text()
    return stat[stat.rfind(')') + 2:].split()[19]


DEAD_PID = 2 ** 22 + 12345   # above the usual pid_max


class Fixture(unittest.TestCase):
    settings_values = {'pm_sessions': 'two'}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / 'home'
        self.home.mkdir()
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        for name, body in (('zellij', FAKE_ZELLIJ), ('claude', FAKE_CLAUDE)):
            path = self.bin / name
            path.write_text('#!' + sys.executable + '\n' + body)
            path.chmod(0o755)
        self.project = self.base / 'work area' / 'My Project'
        (self.project / '.claude').mkdir(parents=True)
        self.settings_file = self.project / '.claude/squad.local.md'
        self.log = self.base / 'fake.log'
        self.log.touch()
        self.state_file = self.base / 'zellij.json'
        self.write_settings(**self.settings_values)
        env = {'PATH': str(self.bin) + ':/usr/bin:/bin', 'HOME': str(self.home), 'LANG': 'C.UTF-8',
               'FAKE_LOG': str(self.log), 'FAKE_ZELLIJ_STATE': str(self.state_file)}
        p = patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.zstate({'sessions': {'claude': {'tabs': [{'id': 0, 'name': 'Tab #1', 'pane': 0}], 'clients': []}},
                     'next': 5})

    # --- helpers ---------------------------------------------------------------

    def write_settings(self, **values):
        base = {'repository': 'example/project', 'scratch_root': str(self.base / 'scratch'),
                'project_manager_model': 'opus', 'project_manager_effort': 'high',
                'conductor_tab': 'lead', 'conductor_session': 'claude'}
        base.update(values)
        lines = ['%s: %s' % (k, v) for k, v in base.items() if v is not None]
        self.settings_file.write_text('---\n' + '\n'.join(lines) + '\n---\n')

    def config(self, **extra):
        config = pm.settings(str(self.settings_file))
        config.update(project_dir=str(self.project), settings_file=str(self.settings_file))
        config.update(extra)
        return config

    def zstate(self, value=None):
        if value is not None:
            self.state_file.write_text(json.dumps(value))
        return json.loads(self.state_file.read_text())

    def calls(self, program='zellij'):
        lines = [json.loads(line) for line in self.log.read_text().splitlines() if line]
        return [line[1:] for line in lines if line[0] == program]

    def actions(self, name):
        return [c for c in self.calls() if len(c) > 3 and c[0] == '--session' and c[3] == name]

    def tabs(self, session='claude'):
        return self.zstate()['sessions'][session]['tabs']

    def add_tab(self, name, tid, session='claude'):
        state = self.zstate()
        state['sessions'][session]['tabs'].append({'id': tid, 'name': name, 'pane': tid + 100})
        self.zstate(state)

    def directory(self):
        return pm.pm_dir(self.config())

    def record(self, role):
        return pm.read(self.directory() / (role + '.json'))

    def put_record(self, role, **values):
        names = pm.names(self.config())
        record = {'schema': 1, 'role': role, 'launch_id': 'old-launch', 'session_id': values.pop('session_id', None),
                  'name': names.get(role, names['work']), 'tab': 'board' if role == 'management' else 'lead',
                  'tab_id': None, 'zellij_session': 'claude', 'project': str(self.project), 'pid': DEAD_PID,
                  'pid_started': '1', 'status': 'running', 'reason': '', 'started_at': 1.0,
                  'hook_seen_at': 2.0, 'messaging_socket': None}
        record.update(values)
        self.directory().mkdir(parents=True, exist_ok=True)
        pm.atomic(self.directory() / (role + '.json'), record)
        return record

    def live(self):
        return {'pid': os.getpid(), 'pid_started': own_start()}

    def ended_in(self, pane):
        """An activity record proving the conversation in this pane ended (its SessionEnd ran)."""
        sessions = self.base / 'scratch/conductor-sessions'
        sessions.mkdir(parents=True, exist_ok=True)
        sid = 'ended-%s' % pane
        (sessions / (sid + '.json')).write_text(json.dumps({
            'session_id': sid, 'zellij_session': 'claude', 'zellij_pane': str(pane), 'harness_pid': DEAD_PID,
            'harness_started': '1', 'started_at': 1, 'ended_at': 2}))

    def trust(self, accepted=True):
        (self.home / '.claude.json').write_text(json.dumps(
            {'projects': {str(self.project): {'hasTrustDialogAccepted': accepted}}}))

    def start(self, **kwargs):
        return pm.start(self.config(), **kwargs)


class DefaultMode(Fixture):
    """pm_sessions: two conversations when the setting is left out; one stays available."""
    settings_values = {'pm_sessions': None}

    def test_left_out_means_two(self):
        self.assertEqual(pm.mode(self.config()), 'two')
        plan = self.start(dry_run=True)
        self.assertEqual(sorted(role['role'] for role in plan['roles']), ['management', 'work'])

    def test_one_keeps_the_single_session(self):
        self.write_settings(pm_sessions='one')
        self.assertEqual(pm.mode(self.config()), 'one')
        plan = self.start(dry_run=True)
        self.assertEqual([role['role'] for role in plan['roles']], ['single'])

    def started_notes(self):
        err = io.StringIO()
        with patch('sys.stderr', err):
            result = self.start()
        return err.getvalue(), result['notes']

    def test_a_missing_line_is_named_at_every_start(self):
        for _ in range(2):
            err, notes = self.started_notes()
            self.assertIn('NOTE two conversations', err)
            self.assertIn('write pm_sessions: one in .claude/squad.local.md to keep one', err)
            self.assertTrue([n for n in notes if n.startswith('two conversations')], notes)

    def assert_silent_with(self, value):
        self.write_settings(pm_sessions=value)
        err, notes = self.started_notes()
        self.assertNotIn('two conversations', err)
        self.assertFalse([n for n in notes if n.startswith('two conversations')], notes)

    def test_one_silences_the_note(self):
        self.assert_silent_with('one')

    def test_two_silences_the_note(self):
        self.assert_silent_with('two')


class Argv(Fixture):
    def test_argv_management_first_start(self):
        self.start()
        record = self.record('management')
        argv = pm.argv(record)
        names = pm.names(self.config())
        self.assertEqual(argv[:3], ['claude', '-n', names['management']])
        self.assertEqual(argv[argv.index('--session-id') + 1], record['session_id'])
        self.assertNotIn('--resume', argv)
        self.assertEqual(argv[argv.index('--remote-control') + 1], names['management'])
        settings_file = argv[argv.index('--settings') + 1]
        self.assertEqual(settings_file, str(self.directory() / 'management-settings.json'))
        role_file = Path(argv[argv.index('--append-system-prompt-file') + 1])
        self.assertEqual(role_file, self.directory() / 'management.md')
        text = role_file.read_text()
        self.assertIn(names['work'], text)
        self.assertNotIn('{{', text)
        self.assertEqual(argv[argv.index('--model') + 1], 'opus')
        self.assertEqual(argv[argv.index('--effort') + 1], 'high')
        self.assertEqual(argv[-1], pm.GREETING)

    def test_argv_work_first_start(self):
        self.start()
        argv = pm.argv(self.record('work'))
        self.assertEqual(json.loads(argv[argv.index('--settings') + 1]), {'crossSessionInbound': 'accept'})
        self.assertNotIn('--remote-control', argv)
        self.assertEqual(Path(argv[argv.index('--append-system-prompt-file') + 1]), self.directory() / 'work.md')
        self.assertIn('Requested conversation: delivery', argv[-1])
        self.assertIn('skills/project-manager/SKILL.md', argv[-1])

    def test_argv_resume_has_no_prompt(self):
        self.put_record('management', session_id='11111111-1111-4111-8111-111111111111')
        self.put_record('work', session_id='22222222-2222-4222-8222-222222222222')
        self.start()
        for role, sid in (('management', '11111111-1111-4111-8111-111111111111'),
                          ('work', '22222222-2222-4222-8222-222222222222')):
            argv = pm.argv(self.record(role))
            self.assertEqual(argv[argv.index('--resume') + 1], sid)
            self.assertNotIn('--session-id', argv)
            self.assertIn('-n', argv)
            self.assertIn('--settings', argv)
            self.assertEqual(argv[-2], '--append-system-prompt-file', role)
        self.assertIn('--remote-control', pm.argv(self.record('management')))

    def test_session_id_written_before_launch(self):
        self.start()
        opened = [t for t in self.tabs() if t.get('command')]
        self.assertEqual([t['name'] for t in opened], ['lead', 'board'])
        for tab in opened:
            role = tab['command'][tab['command'].index('_run') + 1]
            seen = tab['seen_record']
            self.assertIsNotNone(seen, 'no record when the tab opened')
            self.assertEqual(seen['session_id'], self.record(role)['session_id'])
            self.assertEqual(seen['launch_id'], tab['command'][tab['command'].index('_run') + 2])
            self.assertEqual(seen['status'], 'launching')

    def test_management_settings_file_allow_list(self):
        self.start()
        data = json.loads((self.directory() / 'management-settings.json').read_text())
        scripts = str(PLUGIN.resolve() / 'scripts')
        self.assertEqual(data['crossSessionInbound'], 'accept')
        self.assertIs(data['agentPushNotifEnabled'], True)
        self.assertEqual(data['permissions']['allow'], [
            'Read(/' + str(self.directory()) + '/**)',
            'Bash(bash ' + scripts + '/squad.sh board)',
            'Bash(bash ' + scripts + '/squad.sh relay *)',
            'Bash(squad relay *)', 'Bash(squad board)', 'Bash(squad alert *)', 'Bash(gh issue view *)',
            'PushNotification', 'SendMessage', 'ListAgents', 'ToolSearch'])

    def test_management_allow_list_has_no_board_writes(self):
        self.start()
        rules = json.loads((self.directory() / 'management-settings.json').read_text())['permissions']['allow']
        scripts = str(PLUGIN.resolve() / 'scripts')

        def allowed(command):
            for rule in rules:
                if not rule.startswith('Bash(') or not rule.endswith(')'):
                    continue
                body = rule[5:-1]
                if command == body or (body.endswith('*') and command.startswith(body[:-1])):
                    return True
            return False
        for prefix in ('squad', 'bash ' + scripts + '/squad.sh'):
            self.assertTrue(allowed(prefix + ' board'))
            for write in (' board restore backup.json --apply', ' boards', ' board-x',
                          ' board snapshot', ' board; rm -rf x'):
                self.assertFalse(allowed(prefix + write), prefix + write)

    def test_management_permission_mode_separate_from_work(self):
        self.start(dry_run=True)
        plan = {r['role']: r['argv'] for r in self.start(dry_run=True)['roles']}
        self.assertEqual(plan['management'][plan['management'].index('--permission-mode') + 1], 'default')
        self.assertNotIn('--permission-mode', plan['work'])
        self.write_settings(pm_sessions='two', work_permission_mode='acceptEdits', management_permission_mode='plan')
        plan = {r['role']: r['argv'] for r in self.start(dry_run=True)['roles']}
        self.assertEqual(plan['management'][plan['management'].index('--permission-mode') + 1], 'plan')
        self.assertEqual(plan['work'][plan['work'].index('--permission-mode') + 1], 'acceptEdits')

    def test_names_include_path_hash(self):
        first = pm.names(self.config())
        other = self.base / 'elsewhere' / 'My Project'
        second = pm.names(self.config(project_dir=str(other)))
        self.assertNotEqual(first['management'], second['management'])
        self.assertRegex(first['management'], r'^My-Project-[0-9a-f]{4}-board$')
        self.assertRegex(first['work'], r'^My-Project-[0-9a-f]{4}-work$')
        long = pm.names(self.config(project_dir=str(self.base / ('x y.' * 20))))
        self.assertRegex(long['work'], r'^[A-Za-z0-9_-]{1,30}-[0-9a-f]{4}-work$')
        named = pm.names(self.config(management_name='front', work_name='back'))
        self.assertEqual(named, {'management': 'front', 'work': 'back'})


class RemoteControlAndPush(Fixture):
    """pm_remote_control and pm_push: on by default for the management session; off for every launched one."""

    def flag_settings(self, argv):
        value = argv[argv.index('--settings') + 1]
        return json.loads(Path(value).read_text() if value.startswith('/') else value)

    def test_defaults_keep_remote_control_and_push_on_for_management(self):
        self.start()
        management, work = pm.argv(self.record('management')), pm.argv(self.record('work'))
        self.assertIn('--remote-control', management)
        self.assertIs(self.flag_settings(management)['agentPushNotifEnabled'], True)
        self.assertNotIn('remoteControlAtStartup', self.flag_settings(management))
        self.assertEqual(self.flag_settings(work), {'crossSessionInbound': 'accept'})
        self.assertIs(self.record('management')['push'], True)
        self.assertIs(self.record('work')['push'], False)

    def test_off_passes_no_flag_and_writes_both_off_in_every_settings(self):
        # The user's own settings may turn Remote Control on at startup; the flag settings beat them.
        self.write_settings(pm_sessions='two', pm_remote_control='off', pm_push='off')
        self.start()
        for role in ('management', 'work'):
            argv = pm.argv(self.record(role))
            self.assertFalse([a for a in argv if a.startswith('--remote-control')], role)
            data = self.flag_settings(argv)
            self.assertIs(data['remoteControlAtStartup'], False, role)
            self.assertIs(data['agentPushNotifEnabled'], False, role)
            self.assertEqual(data['crossSessionInbound'], 'accept')
            self.assertIs(self.record(role)['remote_control'], False)
            self.assertIs(self.record(role)['push'], False)
        allow = json.loads((self.directory() / 'management-settings.json').read_text())['permissions']['allow']
        self.assertNotIn('PushNotification', allow)

    def test_each_setting_alone(self):
        self.write_settings(pm_sessions='two', pm_push='OFF')
        plan = {r['role']: r['argv'] for r in self.start(dry_run=True)['roles']}
        self.assertIn('--remote-control', plan['management'])
        self.assertIs(self.start(dry_run=True)['management_settings']['agentPushNotifEnabled'], False)
        self.assertNotIn('remoteControlAtStartup', self.start(dry_run=True)['management_settings'])
        self.write_settings(pm_sessions='two', pm_remote_control='off')
        plan = self.start(dry_run=True)
        self.assertNotIn('--remote-control', plan['roles'][1]['argv'])
        self.assertIs(plan['management_settings']['agentPushNotifEnabled'], True)
        self.assertIs(plan['management_settings']['remoteControlAtStartup'], False)

    def test_the_single_session_gets_both_off_too(self):
        self.write_settings(pm_sessions='one', pm_remote_control='off', pm_push='off')
        self.start()
        argv = pm.argv(self.record('single'))
        self.assertNotIn('--remote-control', argv)
        self.assertEqual(self.flag_settings(argv), {'remoteControlAtStartup': False, 'agentPushNotifEnabled': False})

    def test_another_value_is_refused_before_anything_starts(self):
        self.write_settings(pm_sessions='two', pm_push='maybe')
        with self.assertRaisesRegex(ValueError, 'pm_push must be on or off, not maybe'):
            self.start()
        self.assertEqual(self.calls(), [])


SPY_CLAUDE = r'''
import json, os, sys
if '--version' in sys.argv:
    print('2.1.336 (Claude Code)')
    sys.exit(0)
with open(os.environ['SPY_LOG'], 'a') as f:
    f.write(json.dumps({'argv': sys.argv[1:], 'env': dict(os.environ)}) + '\n')
'''


class Connectors(Fixture):
    """pm_connectors: the sessions Squad starts run without the account's claude.ai connectors.
    Each test runs the very command a tab is opened with, as a process, so the claude it starts is
    the one checked: its environment must carry ENABLE_CLAUDEAI_MCP_SERVERS=false."""

    SWITCH = 'ENABLE_CLAUDEAI_MCP_SERVERS'

    def setUp(self):
        super().setUp()
        (self.bin / 'claude').write_text('#!' + sys.executable + '\n' + SPY_CLAUDE)
        self.spy = self.base / 'spy.log'
        os.environ['SPY_LOG'] = str(self.spy)
        # The parent may be a Claude Code session with connectors on and a bridge of its own.
        os.environ.update({self.SWITCH: 'true', 'CLAUDE_CODE_BRIDGE_SESSION_ID': 'parent-bridge',
                           'CLAUDE_CODE_SESSION_ID': 'parent', 'CLAUDE_CODE_MESSAGING_TOKEN': 'parent-token'})
        self.trust()

    def launched(self):
        """Run every tab's command the fake zellij was given since the last call; return each
        started claude's argv and environment, by role."""
        seen = {}
        done = self.__dict__.setdefault('done', set())
        for tab in [t for s in self.zstate()['sessions'].values() for t in s['tabs'] if t.get('command')]:
            command = tab['command']
            role, launch = command[command.index('_run') + 1], command[command.index('_run') + 2]
            if launch in done:
                continue
            done.add(launch)
            self.spy.write_text('')
            out = subprocess.run(command, capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            [started] = [json.loads(line) for line in self.spy.read_text().splitlines()]
            seen[role] = started
        return seen

    def flags(self, argv):
        value = argv[argv.index('--settings') + 1] if '--settings' in argv else '{}'
        return json.loads(Path(value).read_text() if value.startswith('/') else value)

    def off(self, started):
        """Both layers: the variable in the environment, and the flag setting, which a settings file's
        env block cannot undo."""
        return (started['env'].get(self.SWITCH) == 'false'
                and self.flags(started['argv']).get('disableClaudeAiConnectors') is True)

    def test_off_every_started_session_runs_without_connectors(self):
        self.write_settings(pm_sessions='two', pm_connectors='off')
        self.start()
        seen = self.launched()
        self.assertEqual(sorted(seen), ['management', 'work'])
        for role, started in seen.items():
            self.assertTrue(self.off(started), '%s started with %s=%r' % (role, self.SWITCH, started['env'].get(self.SWITCH)))
            for key in ('CLAUDE_CODE_BRIDGE_SESSION_ID', 'CLAUDE_CODE_SESSION_ID', 'CLAUDE_CODE_MESSAGING_TOKEN'):
                self.assertNotIn(key, started['env'], role)
            self.assertIs(self.record(role)['connectors'], False)

    def test_off_holds_when_a_session_is_started_again(self):
        # A switch-over or a wake brings a session back through squad start: replaced, resumed,
        # in the background as the conductor runs it. Each start carries the switch again.
        self.write_settings(pm_sessions='two', pm_connectors='off')
        self.start()
        self.launched()
        for role in ('work', 'management'):
            record = self.record(role)
            record.update(pid=DEAD_PID, pid_started='1', hook_seen_at=2.0)
            pm.atomic(self.directory() / (role + '.json'), record)
        self.start(background=True)
        seen = self.launched()
        self.assertEqual(sorted(seen), ['management', 'work'])
        for role, started in seen.items():
            self.assertIn('--resume', started['argv'], role)
            self.assertTrue(self.off(started), role)

    def test_work_off_keeps_the_management_sessions_connectors(self):
        self.write_settings(pm_sessions='two', pm_connectors='work-off')
        self.start()
        seen = self.launched()
        self.assertTrue(self.off(seen['work']))
        # Left as the user's own environment says, not forced either way.
        self.assertEqual(seen['management']['env'].get(self.SWITCH), 'true')
        self.assertNotIn('disableClaudeAiConnectors', self.flags(seen['management']['argv']))

    def test_the_single_session_follows_the_work_session(self):
        for value in ('work-off', 'off'):
            with self.subTest(value):
                self.write_settings(pm_sessions='one', pm_connectors=value)
                self.start()
                seen = self.launched()
                self.assertEqual(list(seen), ['single'])
                self.assertTrue(self.off(seen['single']))
                record = self.record('single')
                record.update(pid=DEAD_PID, pid_started='1')
                pm.atomic(self.directory() / 'single.json', record)

    def test_the_default_changes_nothing(self):
        self.start()
        seen = self.launched()
        for role, started in seen.items():
            self.assertEqual(started['env'].get(self.SWITCH), 'true', role)
            self.assertNotIn('disableClaudeAiConnectors', self.flags(started['argv']), role)
            self.assertIs(self.record(role)['connectors'], True)

    def test_dry_run_shows_the_switch(self):
        self.write_settings(pm_sessions='two', pm_connectors='work-off')
        plan = {r['role']: r['env']['set'] for r in self.start(dry_run=True)['roles']}
        self.assertEqual(plan['work'].get(self.SWITCH), 'false')
        self.assertNotIn(self.SWITCH, plan['management'])

    def test_another_value_is_refused_before_anything_starts(self):
        self.write_settings(pm_sessions='two', pm_connectors='maybe')
        with self.assertRaisesRegex(ValueError, 'pm_connectors must be on, work-off or off, not maybe'):
            self.start()
        self.assertEqual(self.calls(), [])


class AutoModeOffer(Fixture):
    """Claude Code offers once to make auto mode the default when the user's settings name another
    default mode and no other settings source names one. Every launched session's flag settings name
    the mode it starts in, so the offer never covers a launched session; the user's settings stay as
    they are."""

    def flag_settings(self, argv):
        value = argv[argv.index('--settings') + 1]
        return json.loads(Path(value).read_text() if value.startswith('/') else value)

    def user_mode(self, mode):
        (self.home / '.claude').mkdir(exist_ok=True)
        (self.home / '.claude/settings.json').write_text(json.dumps(
            {'permissions': {'defaultMode': mode}, 'skipDangerousModePermissionPrompt': True}))

    def mode_of(self, argv):
        return argv[argv.index('--permission-mode') + 1] if '--permission-mode' in argv else None

    def test_every_session_names_its_mode_in_flag_settings_over_a_bypass_default(self):
        self.user_mode('bypassPermissions')
        before = (self.home / '.claude/settings.json').read_text()
        self.start()
        for role, mode in (('management', 'default'), ('work', 'bypassPermissions')):
            argv = pm.argv(self.record(role))
            self.assertEqual(self.flag_settings(argv)['permissions']['defaultMode'], mode, role)
            self.assertEqual(self.mode_of(argv), mode, role)
        self.assertEqual((self.home / '.claude/settings.json').read_text(), before)

    def test_configured_modes_win_and_are_named(self):
        self.user_mode('bypassPermissions')
        self.write_settings(pm_sessions='two', work_permission_mode='acceptEdits', management_permission_mode='plan')
        self.start()
        for role, mode in (('management', 'plan'), ('work', 'acceptEdits')):
            argv = pm.argv(self.record(role))
            self.assertEqual(self.flag_settings(argv)['permissions']['defaultMode'], mode, role)
            self.assertEqual(self.mode_of(argv), mode, role)

    def test_management_keeps_its_allow_list_beside_the_mode(self):
        self.user_mode('acceptEdits')
        self.start()
        data = json.loads((self.directory() / 'management-settings.json').read_text())
        self.assertEqual(data['permissions']['defaultMode'], 'default')
        self.assertIn('SendMessage', data['permissions']['allow'])

    def test_dry_run_shows_the_mode_in_both_flag_settings(self):
        self.user_mode('bypassPermissions')
        plan = self.start(dry_run=True)
        work = [r for r in plan['roles'] if r['role'] == 'work'][0]['argv']
        self.assertEqual(json.loads(work[work.index('--settings') + 1])['permissions']['defaultMode'], 'bypassPermissions')
        self.assertEqual(plan['management_settings']['permissions']['defaultMode'], 'default')

    def test_no_user_default_leaves_work_as_before(self):
        self.start()
        argv = pm.argv(self.record('work'))
        self.assertEqual(self.flag_settings(argv), {'crossSessionInbound': 'accept'})
        self.assertNotIn('--permission-mode', argv)

    def test_the_single_session_names_the_user_mode_too(self):
        self.write_settings(pm_sessions='one')
        self.user_mode('bypassPermissions')
        self.start()
        argv = pm.argv(self.record('single'))
        self.assertEqual(self.flag_settings(argv), {'permissions': {'defaultMode': 'bypassPermissions'}})
        self.assertEqual(self.mode_of(argv), 'bypassPermissions')

    def assert_work_names_no_mode(self):
        argv = pm.argv(self.record('work'))
        self.assertNotIn('--permission-mode', argv)
        self.assertNotIn('permissions', self.flag_settings(argv))

    def test_a_project_mode_beats_the_user_default(self):
        # Project settings rank above the user's: the user's (wider) default must not be pinned over them.
        self.user_mode('bypassPermissions')
        (self.project / '.claude/settings.json').write_text(json.dumps({'permissions': {'defaultMode': 'default'}}))
        self.start()
        self.assert_work_names_no_mode()

    def test_a_local_mode_beats_the_user_default(self):
        self.user_mode('bypassPermissions')
        (self.project / '.claude/settings.local.json').write_text(json.dumps({'permissions': {'defaultMode': 'plan'}}))
        self.start()
        self.assert_work_names_no_mode()

    def test_a_managed_mode_beats_the_user_default(self):
        self.user_mode('bypassPermissions')
        managed = self.base / 'managed-settings.json'
        managed.write_text(json.dumps({'permissions': {'defaultMode': 'acceptEdits'}}))
        with patch.object(pm, 'MANAGED', managed):
            self.start()
        self.assert_work_names_no_mode()

    def test_the_user_settings_follow_claude_config_dir(self):
        config_dir = self.base / 'elsewhere'
        config_dir.mkdir()
        (config_dir / 'settings.json').write_text(json.dumps({'permissions': {'defaultMode': 'acceptEdits'}}))
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(config_dir)}):
            self.start()
        self.assertEqual(self.mode_of(pm.argv(self.record('work'))), 'acceptEdits')

    def test_status_shows_each_mode_and_where_it_came_from(self):
        import pm_cli
        self.user_mode('bypassPermissions')
        self.start()
        lines = pm_cli.status_lines(self.config())
        work = next(line for line in lines if line.startswith('work:'))
        management = next(line for line in lines if line.startswith('management:'))
        self.assertIn('mode bypassPermissions from your own Claude Code settings', work)
        self.assertIn('mode default, the launcher\'s default for management', management)

    def test_status_names_the_project_file_that_sets_the_mode(self):
        import pm_cli
        self.user_mode('bypassPermissions')
        (self.project / '.claude/settings.json').write_text(json.dumps({'permissions': {'defaultMode': 'default'}}))
        self.start()
        work = next(line for line in pm_cli.status_lines(self.config()) if line.startswith('work:'))
        self.assertIn('mode default from %s' % (self.project / '.claude/settings.json'), work)

    def test_an_unreadable_user_settings_file_names_nothing(self):
        (self.home / '.claude').mkdir()
        (self.home / '.claude/settings.json').write_text('{not json')
        self.start()
        self.assertNotIn('--permission-mode', pm.argv(self.record('work')))


class Runner(Fixture):
    def launched(self, role):
        return self.record(role)['launch_id']

    def test_child_session_env_stripped(self):
        self.trust()
        self.start()
        launch = self.launched('work')
        os.environ.update({'CLAUDECODE': '1', 'CLAUDE_CODE_CHILD_SESSION': '1', 'CLAUDE_CODE_ENTRYPOINT': 'cli',
                           'CLAUDE_CODE_MESSAGING_SOCKET': '/x', 'CLAUDE_PROJECT_DIR': '/elsewhere',
                           'SQUAD_SETTINGS': '/elsewhere/s.md', 'SQUAD_OTHER': 'x', 'KEEP_ME': 'yes'})
        with patch.object(pm.os, 'execvpe') as execvpe, patch.object(pm.os, 'chdir'):
            pm.run('work', launch, self.directory())
        program, argv, env = execvpe.call_args.args
        self.assertEqual(program, 'claude')
        self.assertEqual(argv, pm.argv(self.record('work')))
        for key in ('CLAUDECODE', 'CLAUDE_CODE_CHILD_SESSION', 'CLAUDE_CODE_ENTRYPOINT',
                    'CLAUDE_CODE_MESSAGING_SOCKET', 'CLAUDE_PROJECT_DIR', 'SQUAD_OTHER'):
            self.assertNotIn(key, env)
        self.assertEqual(env['KEEP_ME'], 'yes')
        self.assertEqual(env['SQUAD_PM_ROLE'], 'work')
        self.assertEqual(env['SQUAD_PM_LAUNCH'], launch)
        self.assertEqual(env['SQUAD_SETTINGS'], str(self.settings_file))
        self.assertEqual(env['SQUAD_PROJECT_DIR'], str(self.project))
        record = self.record('work')
        self.assertEqual((record['pid'], record['pid_started'], record['status']),
                         (os.getpid(), own_start(), 'running'))

    def test_work_runner_waits_for_management_hook_when_untrusted(self):
        self.start()
        os.environ['SQUAD_PM_POLL'] = '0.02'
        with patch.object(pm.os, 'execvpe') as execvpe, patch.object(pm.os, 'chdir'):
            thread = threading.Thread(target=pm.run, args=('work', self.launched('work'), self.directory()))
            thread.start()
            time.sleep(0.3)
            self.assertEqual(self.record('work')['status'], 'waiting')
            self.assertFalse(execvpe.called)
            management = self.record('management')
            management['hook_seen_at'] = time.time()
            pm.atomic(self.directory() / 'management.json', management)
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(execvpe.called)
        self.assertEqual(self.record('work')['status'], 'running')

    def test_work_runner_no_wait_when_trusted(self):
        self.trust()
        self.start()
        with patch.object(pm.os, 'execvpe') as execvpe, patch.object(pm.os, 'chdir'), \
                patch.object(pm.time, 'sleep', side_effect=AssertionError('waited')):
            pm.run('work', self.launched('work'), self.directory())
        self.assertTrue(execvpe.called)

    def test_work_runner_gives_up_after_timeout_with_reason(self):
        self.start()
        os.environ.update(SQUAD_PM_TRUST_WAIT='0.1', SQUAD_PM_POLL='0.02')
        out = io.StringIO()
        with patch.object(pm.os, 'execvpe') as execvpe, patch('sys.stdout', out):
            code = pm.run('work', self.launched('work'), self.directory())
        self.assertNotEqual(code, 0)
        self.assertFalse(execvpe.called)
        record = self.record('work')
        self.assertEqual(record['status'], 'gave-up')
        self.assertIn('management', record['reason'])
        self.assertIn(record['reason'], out.getvalue())

    def test_runner_refuses_stale_launch_id(self):
        self.trust()
        self.start()
        out = io.StringIO()
        with patch.object(pm.os, 'execvpe') as execvpe, patch('sys.stdout', out):
            code = pm.run('work', 'an-older-launch', self.directory())
        self.assertNotEqual(code, 0)
        self.assertFalse(execvpe.called)
        self.assertIsNone(self.record('work')['pid'])


class Reconcile(Fixture):
    def test_live_record_and_tab_left_alone_and_focused(self):
        self.add_tab('lead', 1)
        self.add_tab('board', 2)
        self.put_record('work', tab_id=1, **self.live())
        self.put_record('management', tab_id=2, **self.live())
        os.environ.update(ZELLIJ='0', ZELLIJ_SESSION_NAME='claude')
        result = self.start()
        self.assertEqual(self.actions('new-tab'), [])
        self.assertEqual(self.actions('close-tab-by-id'), [])
        self.assertEqual(self.actions('go-to-tab-name')[-1][-1], 'board')
        self.assertEqual({r['role']: r['action'] for r in result['roles']}, {'work': 'kept', 'management': 'kept'})

    def test_dead_pid_tab_replaced_with_resume(self):
        self.add_tab('lead', 1)
        self.add_tab('board', 2)
        self.put_record('work', tab_id=1, session_id='22222222-2222-4222-8222-222222222222')
        self.put_record('management', tab_id=2, session_id='11111111-1111-4111-8111-111111111111')
        self.start()
        self.assertEqual(sorted(c[-1] for c in self.actions('close-tab-by-id')), ['1', '2'])
        self.assertEqual(sorted(t['name'] for t in self.tabs()), ['Tab #1', 'board', 'lead'])
        self.assertTrue(self.record('work')['resume'])
        self.assertEqual(self.record('work')['session_id'], '22222222-2222-4222-8222-222222222222')
        self.assertEqual(self.record('management')['session_id'], '11111111-1111-4111-8111-111111111111')

    def test_resurrected_session_with_dead_pids_both_replaced(self):
        state = self.zstate()
        state['sessions']['claude'] = {'exited': True, 'clients': [],
                                      'tabs': [{'id': 1, 'name': 'lead', 'pane': 101},
                                               {'id': 2, 'name': 'board', 'pane': 102}]}
        self.zstate(state)
        self.put_record('work', tab_id=1, session_id='22222222-2222-4222-8222-222222222222')
        self.put_record('management', tab_id=2, session_id='11111111-1111-4111-8111-111111111111')
        # A real resurrected session lists its old tabs only a moment after it is back.
        os.environ['FAKE_RESTORE_DELAY'] = '2'
        result = self.start(background=True)
        self.assertEqual(sorted(c[-1] for c in self.actions('close-tab-by-id')), ['1', '2'])
        self.assertEqual({r['role']: r['action'] for r in result['roles']},
                         {'work': 'replaced', 'management': 'replaced'})
        self.assertTrue(self.record('work')['resume'] and self.record('management')['resume'])

    def test_exited_session_brought_back_before_reading_tabs(self):
        state = self.zstate()
        state['sessions']['claude']['exited'] = True
        self.zstate(state)
        self.start(background=True)
        calls = self.calls()
        attach = calls.index(['attach', '--create-background', 'claude'])
        panes = next(i for i, c in enumerate(calls) if 'list-panes' in c)
        self.assertLess(attach, panes)
        self.assertEqual([t['name'] for t in self.tabs()], ['Tab #1', 'lead', 'board'])

    def created(self, tabs=None):
        """The launcher's own session is not there yet; another one is, so the listing succeeds."""
        state = self.zstate()
        state['sessions'] = {'other': state['sessions'].pop('claude')}
        self.zstate(state)
        if tabs is not None:
            os.environ['FAKE_NEW_SESSION'] = json.dumps(tabs)

    def test_created_session_loses_its_empty_default_tab(self):
        # Seen with real zellij: attach --create-background opens a shell tab, Tab #1, which
        # a newcomer then finds beside the two conversations.
        self.created()
        self.start(background=True)
        self.assertEqual([t['name'] for t in self.tabs()], ['lead', 'board'])
        self.assertEqual([c[-1] for c in self.actions('close-tab-by-id')], ['0'])

    def test_created_tab_running_a_command_is_kept(self):
        # A default layout may start a command in its first tab: that is not an empty shell.
        self.created([{'id': 0, 'name': 'Tab #1', 'pane': 0, 'command': ['htop']}])
        self.start(background=True)
        self.assertEqual(self.actions('close-tab-by-id'), [])
        self.assertEqual([t['name'] for t in self.tabs()], ['Tab #1', 'lead', 'board'])

    def test_created_session_with_two_tabs_keeps_both(self):
        self.created([{'id': 0, 'name': 'Tab #1', 'pane': 0}, {'id': 1, 'name': 'Tab #2', 'pane': 1}])
        self.start(background=True)
        self.assertEqual(self.actions('close-tab-by-id'), [])

    def test_created_tab_with_an_exited_pane_or_a_role_name_is_kept(self):
        for tab in ({'id': 0, 'name': 'Tab #1', 'pane': 0, 'exited': True},
                    {'id': 0, 'name': 'board', 'pane': 0}):
            with self.subTest(tab=tab):
                self.zstate({'sessions': {'other': {'tabs': [], 'clients': []}}, 'next': 5})
                (self.directory() / 'management.json').unlink(missing_ok=True)
                (self.directory() / 'work.json').unlink(missing_ok=True)
                os.environ['FAKE_NEW_SESSION'] = json.dumps([tab])
                try:
                    self.start(background=True)
                except ValueError:
                    pass   # a bare tab with a role's name is refused as ambiguous: also fine
                self.assertEqual(self.actions('close-tab-by-id'), [])

    def test_created_tab_that_a_role_record_names_is_kept(self):
        self.created()
        self.put_record('single', tab_id=0, **self.live())   # a record of the other mode
        self.start(background=True)
        self.assertEqual(self.actions('close-tab-by-id'), [])
        self.assertIn('Tab #1', [t['name'] for t in self.tabs()])

    def test_created_tab_that_changed_before_the_close_is_kept(self):
        # Re-read just before closing: a pane split into the tab meanwhile means it is in use.
        self.created()
        os.environ['FAKE_SPLIT_FIRST_TAB'] = '1'
        self.start(background=True)
        self.assertEqual(self.actions('close-tab-by-id'), [])

    def test_no_session_at_all_is_a_listing_that_worked(self):
        # A newcomer's very first zellij session: list-sessions exits 1 saying no session exists.
        # That is an empty listing, not a failure, so the run created the session and its empty
        # shell tab goes.
        state = self.zstate()
        del state['sessions']['claude']
        self.zstate(state)
        self.assertEqual(pm.sessions(), {})
        result = self.start(background=True)
        self.assertEqual(result['session'], 'created')
        self.assertEqual([t['name'] for t in self.tabs()], ['lead', 'board'])
        self.assertEqual([c[-1] for c in self.actions('close-tab-by-id')], ['0'])

    def test_a_failed_session_listing_closes_nothing(self):
        # Any other non-zero exit is a real failure; it does not prove the session was created
        # by this run, so its tabs are never closed.
        for message in ('Error: could not connect to the server', ''):
            with self.subTest(message=message):
                # Fails twice: once for the assertion here, once for the launcher's first listing.
                self.zstate({'sessions': {}, 'next': 5, 'list_fail': 2})
                for role in ('management', 'work'):
                    (self.directory() / (role + '.json')).unlink(missing_ok=True)
                os.environ['FAKE_LIST_FAIL'] = message
                os.environ['FAKE_NEW_SESSION'] = json.dumps([{'id': 0, 'name': 'Tab #1', 'pane': 0}])
                self.assertIsNone(pm.sessions())
                result = self.start(background=True)
                self.assertEqual(self.actions('close-tab-by-id'), [])
                self.assertIn('Tab #1', [t['name'] for t in self.tabs()])
                self.assertNotEqual(result['session'], 'created')

    def test_two_starts_racing_on_a_new_session_close_nothing(self):
        # Both listed the sessions before either created it, so both believe they created it.
        # The first opened work and then failed; the second, after the lock, must not close
        # the first run's tab nor the shell tab beside it.
        self.created()
        real = pm.sessions
        first = []

        def listing():
            if not first:
                first.append(1)
                return {'other': False}
            return real()
        state = self.zstate()
        state['sessions']['claude'] = {'clients': [], 'tabs': [
            {'id': 0, 'name': 'Tab #1', 'pane': 0},
            {'id': 3, 'name': 'lead', 'pane': 103, 'command': ['python3', 'pm_sessions.py', '_run', 'work']}]}
        self.zstate(state)
        self.put_record('work', tab_id=3, **self.live())
        with patch.object(pm, 'sessions', listing):
            result = self.start(background=True)
        self.assertEqual(result['session'], 'created')
        self.assertEqual(self.actions('close-tab-by-id'), [])
        self.assertEqual(sorted(t['name'] for t in self.tabs()), ['Tab #1', 'board', 'lead'])

    def test_racing_start_after_the_shell_tab_went_closes_nothing(self):
        # The first run already closed the shell tab: the one tab left is the first run's role tab.
        self.created()
        real = pm.sessions
        first = []

        def listing():
            if not first:
                first.append(1)
                return {'other': False}
            return real()
        state = self.zstate()
        state['sessions']['claude'] = {'clients': [], 'tabs': [
            {'id': 3, 'name': 'lead', 'pane': 103, 'command': ['python3', 'pm_sessions.py', '_run', 'work']}]}
        self.zstate(state)
        self.put_record('work', tab_id=3, **self.live())
        with patch.object(pm, 'sessions', listing):
            self.start(background=True)
        self.assertEqual(self.actions('close-tab-by-id'), [])

    def test_dead_record_never_closes_a_tab_that_is_not_its_own(self):
        # One mode: a dead single record for tab 1; tab 7 of the same name is someone else's.
        self.write_settings(pm_sessions='one')
        self.put_record('single', tab_id=1, session_id='22222222-2222-4222-8222-222222222222')
        self.add_tab('lead', 7)
        with self.assertRaisesRegex(ValueError, 'squad start --repair'):
            self.start(background=True)
        self.assertEqual(self.actions('close-tab-by-id'), [])
        self.assertEqual(self.actions('new-tab'), [])
        # No activity record proves tab 7's conversation ended: --repair leaves it too.
        with self.assertRaisesRegex(ValueError, 'did not close tab lead'):
            self.start(background=True, repair=True)
        self.assertEqual(self.actions('close-tab-by-id'), [])
        self.ended_in(107)
        result = self.start(background=True, repair=True)
        self.assertEqual([c[-1] for c in self.actions('close-tab-by-id')], ['7'])
        self.assertEqual(result['roles'][0]['role'], 'single')

    def test_resurrected_session_matches_the_dead_record_by_name(self):
        # Restored tabs get new ids, so after a resurrection the name is the only link.
        self.write_settings(pm_sessions='one')
        state = self.zstate()
        state['sessions']['claude'] = {'exited': True, 'clients': [], 'tabs': [{'id': 7, 'name': 'lead', 'pane': 107}]}
        self.zstate(state)
        self.put_record('single', tab_id=1, session_id='22222222-2222-4222-8222-222222222222')
        result = self.start(background=True)
        self.assertEqual([c[-1] for c in self.actions('close-tab-by-id')], ['7'])
        self.assertEqual(result['roles'][0]['action'], 'replaced')

    def test_new_tab_without_id_found_by_listing(self):
        os.environ['FAKE_NEWTAB_SILENT'] = '1'
        self.start(background=True)
        tabs = {t['name']: t['id'] for t in self.tabs()}
        self.assertEqual(self.record('work')['tab_id'], tabs['lead'])
        self.assertEqual(self.record('management')['tab_id'], tabs['board'])

    def test_live_record_without_tab_id_repaired(self):
        self.add_tab('board', 2)
        self.put_record('management', tab_id=None, **self.live())
        with self.assertRaisesRegex(ValueError, 'squad start --repair'):
            self.start(role='management')
        result = self.start(role='management', repair=True)
        self.assertEqual(result['roles'][0]['action'], 'kept')
        self.assertEqual(self.record('management')['tab_id'], 2)
        self.assertEqual(self.actions('close-tab-by-id'), [])
        self.assertEqual(self.actions('new-tab'), [])

    def test_ambiguous_record_refused_with_repair_hint(self):
        self.directory().mkdir(parents=True)
        (self.directory() / 'work.json').write_text('{not json')
        with self.assertRaisesRegex(ValueError, 'squad start --repair'):
            self.start()
        self.assertEqual(self.actions('new-tab'), [])
        self.start(repair=True)
        self.assertEqual(self.record('work')['status'], 'launching')
        # Two tabs of the role's name are ambiguous too; --repair closes them by id.
        self.add_tab('board', 30)
        self.add_tab('board', 31)
        self.put_record('management', tab_id=None)
        with self.assertRaisesRegex(ValueError, 'squad start --repair'):
            self.start(role='management')
        with self.assertRaisesRegex(ValueError, 'did not close tab board'):
            self.start(role='management', repair=True)
        for tab in self.tabs():
            if tab['name'] == 'board':
                self.ended_in(tab['pane'])
        self.start(role='management', repair=True)
        self.assertTrue({'30', '31'} <= {c[-1] for c in self.actions('close-tab-by-id')})
        self.assertEqual(len([t for t in self.tabs() if t['name'] == 'board']), 1)

    def test_second_live_name_refused(self):
        # The record's process is alive, but not in the role's tab: it runs elsewhere.
        self.add_tab('board', 2)
        self.put_record('management', tab_id=9, **self.live())
        for repair in (False, True):
            with self.assertRaisesRegex(ValueError, 'process %d' % os.getpid()):
                self.start(role='management', repair=repair)
        self.assertEqual(self.actions('new-tab'), [])
        self.assertEqual(self.actions('close-tab-by-id'), [])


class Presentation(Fixture):
    def test_background_start_never_focuses_or_attaches(self):
        result = self.start(background=True)
        self.assertNotIn('attach', result)
        self.assertEqual(self.actions('go-to-tab-name'), [])
        os.environ.update(ZELLIJ='0', ZELLIJ_SESSION_NAME='claude')
        self.put_record('management', tab_id=self.record('management')['tab_id'])
        result = self.start(background=True, role='management')
        self.assertNotIn('attach', result)
        self.assertEqual(self.actions('go-to-tab-name'), [])

    def test_background_start_returns_client_focus(self):
        state = self.zstate()
        state['sessions']['claude']['clients'] = [{'id': 1, 'pane': 0}]
        self.zstate(state)
        self.start(background=True)
        self.assertEqual(self.actions('go-to-tab-name')[-1][-1], 'Tab #1')
        self.assertGreater(self.calls().index(self.actions('go-to-tab-name')[-1]),
                           self.calls().index(self.actions('new-tab')[-1]))
        self.assertEqual(self.zstate()['sessions']['claude']['clients'][0]['pane'], 0)

    def test_outside_zellij_attaches_after_management_tab(self):
        result = self.start()
        self.assertEqual(result['attach'], 'claude')
        self.assertEqual(self.actions('new-tab')[-1][self.actions('new-tab')[-1].index('--name') + 1], 'board')
        err = io.StringIO()
        with patch.object(pm.os, 'execvp') as execvp, patch.object(pm, 'interactive', return_value=True), \
                patch('sys.stderr', err):
            pm.attach(result)
        execvp.assert_called_once_with('zellij', ['zellij', 'attach', 'claude'])
        self.assertIn("Choose 'Yes, I trust this folder' (the default answer is No).", err.getvalue())
        err = io.StringIO()
        with patch.object(pm.os, 'execvp') as execvp, patch.object(pm, 'interactive', return_value=False), \
                patch('sys.stderr', err):
            pm.attach(result)
        self.assertFalse(execvp.called)
        self.assertIn('zellij attach claude', err.getvalue())

    def test_inside_other_session_prints_detach_hint(self):
        os.environ.update(ZELLIJ='0', ZELLIJ_SESSION_NAME='other')
        result = self.start()
        self.assertIn('Detach first (Ctrl+o, then d), then run: zellij attach claude', result['hint'])
        self.assertNotIn('attach', result)
        self.assertEqual(self.actions('go-to-tab-name'), [])

    def test_inside_zellij_without_conductor_session_uses_current(self):
        self.write_settings(pm_sessions='two', conductor_session=None)
        state = self.zstate()
        state['sessions']['mine'] = {'tabs': [{'id': 0, 'name': 'Tab #1', 'pane': 0}], 'clients': []}
        self.zstate(state)
        os.environ.update(ZELLIJ='0', ZELLIJ_SESSION_NAME='mine')
        # start.sh exports the settings default (claude); only the file's own value counts.
        pm.start(self.config(conductor_session='claude'))
        self.assertEqual(self.record('work')['zellij_session'], 'mine')
        self.assertEqual([t['name'] for t in self.tabs('mine')], ['Tab #1', 'lead', 'board'])
        self.assertEqual(self.actions('go-to-tab-name')[-1][:2], ['--session', 'mine'])


class Legacy(Fixture):
    def meeting_record(self, **values):
        directory = meeting.namespace(self.config(), 'claude-code')
        record = {'id': 'm1', 'kind': 'pm', 'status': 'running', 'tab': 'squad-pm-old', 'zellij_session': 'claude',
                  'session_id': '33333333-3333-4333-8333-333333333333', 'pid': os.getpid()}
        record.update(values)
        pm.atomic(directory / 'pm.json', record)
        return directory / 'pm.json'

    def test_legacy_meeting_pm_refused_with_exit_hint(self):
        self.add_tab('squad-pm-old', 3)
        self.meeting_record()
        with self.assertRaisesRegex(ValueError, 'Type /exit in tab squad-pm-old, then run squad start again'):
            self.start()
        self.assertEqual(self.actions('new-tab'), [])
        adopt = pm.read(self.directory() / 'adopt.json')
        self.assertEqual(adopt['session_id'], '33333333-3333-4333-8333-333333333333')

    def test_hand_started_pm_refused_with_exit_hint(self):
        self.add_tab('lead', 7)
        sessions = self.base / 'scratch/conductor-sessions'
        sessions.mkdir(parents=True)
        (sessions / 'x.json').write_text(json.dumps({
            'session_id': '44444444-4444-4444-8444-444444444444', 'zellij_session': 'claude',
            'zellij_pane': '107', 'harness_pid': os.getpid(), 'harness_started': own_start(), 'started_at': 5}))
        with self.assertRaisesRegex(ValueError, 'Type /exit in tab lead, then run squad start again'):
            self.start()
        self.assertEqual(self.actions('new-tab'), [])
        self.assertEqual(pm.read(self.directory() / 'adopt.json')['session_id'],
                         '44444444-4444-4444-8444-444444444444')
        # Still running at the second run: refused again, nothing closed.
        with self.assertRaisesRegex(ValueError, 'Type /exit in tab lead'):
            self.start()
        self.assertEqual(self.actions('close-tab-by-id'), [])

    def activity(self, pane, sid, **values):
        sessions = self.base / 'scratch/conductor-sessions'
        sessions.mkdir(parents=True, exist_ok=True)
        record = {'session_id': sid, 'zellij_session': 'claude', 'zellij_pane': str(pane),
                  'harness_pid': os.getpid(), 'harness_started': own_start(), 'started_at': 5}
        record.update(values)
        (sessions / (sid + '.json')).write_text(json.dumps(record))

    def never_touched(self):
        self.assertEqual(self.actions('close-tab-by-id'), [])
        self.assertEqual(self.actions('new-tab'), [])
        self.assertEqual([c for c in self.calls() if len(c) > 3 and c[3].startswith('write')], [])

    def test_hand_started_management_is_never_closed_even_with_repair(self):
        self.add_tab('board', 8)
        self.activity(108, '99999999-9999-4999-8999-999999999999')
        for repair in (False, True):
            with self.assertRaisesRegex(ValueError, 'did not start.*Type /exit in tab board, then run squad start'):
                self.start(repair=repair)
        self.never_touched()

    def test_both_hand_started_sessions_named_in_one_message_then_switched(self):
        self.add_tab('lead', 7)
        self.add_tab('board', 8)
        self.activity(107, '44444444-4444-4444-8444-444444444444')
        self.activity(108, '99999999-9999-4999-8999-999999999999')
        with self.assertRaises(ValueError) as caught:
            self.start()
        said = str(caught.exception)
        self.assertIn('Type /exit in tab lead and in tab board, then run squad start again', said)
        self.assertIn('carries on as the work session', said)
        self.never_touched()
        # The owner types /exit in both and closes the two tabs: the work conversation is resumed.
        for pane, sid in ((107, '44444444-4444-4444-8444-444444444444'), (108, '99999999-9999-4999-8999-999999999999')):
            self.activity(pane, sid, harness_pid=DEAD_PID, ended_at=9)
        state = self.zstate()
        state['sessions']['claude']['tabs'] = [t for t in self.tabs() if t['name'] not in ('lead', 'board')]
        self.zstate(state)
        adopt = pm.read(self.directory() / 'adopt.json')
        self.assertEqual(adopt['session_id'], '44444444-4444-4444-8444-444444444444')
        adopt['harness_pid'] = DEAD_PID
        pm.atomic(self.directory() / 'adopt.json', adopt)
        self.start()
        work = self.record('work')
        self.assertTrue(work['resume'])
        self.assertEqual(work['session_id'], '44444444-4444-4444-8444-444444444444')
        self.assertFalse(self.record('management')['resume'])

    def test_hand_started_single_session_named_plainly(self):
        self.write_settings(pm_sessions='one')
        self.add_tab('lead', 7)
        self.activity(107, '44444444-4444-4444-8444-444444444444')
        with self.assertRaisesRegex(ValueError, 'did not start.*carries on as the Project Manager session'):
            self.start(repair=True)
        self.never_touched()

    def test_hand_started_pm_over_a_dead_record_is_not_closed(self):
        self.add_tab('lead', 7)
        self.put_record('work', tab_id=7, session_id='22222222-2222-4222-8222-222222222222')
        sessions = self.base / 'scratch/conductor-sessions'
        sessions.mkdir(parents=True)
        (sessions / 'x.json').write_text(json.dumps({
            'session_id': '44444444-4444-4444-8444-444444444444', 'zellij_session': 'claude',
            'zellij_pane': '107', 'harness_pid': os.getpid(), 'harness_started': own_start(), 'started_at': 5}))
        with self.assertRaisesRegex(ValueError, 'Type /exit in tab lead'):
            self.start()
        self.assertEqual(self.actions('close-tab-by-id'), [])

    def test_hand_started_pm_without_harness_pid_needs_repair(self):
        # One mode; a PM in conductor_tab with no activity record of a live harness.
        self.write_settings(pm_sessions='one')
        self.add_tab('lead', 7)
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, 'Type /exit in tab lead.*squad start --repair'):
                self.start(background=True)
        self.assertEqual(self.actions('close-tab-by-id'), [])
        self.assertEqual(self.actions('new-tab'), [])
        # No activity record proves the tab's conversation ended (hooks older than 0.8.0, say):
        # --repair does not close it either, and names it.
        with self.assertRaisesRegex(ValueError, 'did not close tab lead.*close tab lead yourself'):
            self.start(background=True, repair=True)
        self.never_touched()
        # Once a record in it is proven ended, --repair closes it.
        self.activity(107, '44444444-4444-4444-8444-444444444444', harness_pid=DEAD_PID, ended_at=9)
        self.start(background=True, repair=True)
        self.assertEqual([c[-1] for c in self.actions('close-tab-by-id')], ['7'])
        self.assertFalse((self.directory() / 'adopt.json').exists())

    def test_meeting_adoption_checks_the_start_time(self):
        self.add_tab('squad-pm-old', 3)
        self.meeting_record()
        with self.assertRaises(ValueError):
            self.start()
        adopt = pm.read(self.directory() / 'adopt.json')
        self.assertEqual(adopt['pid_started'], own_start())
        # The pid now names another process: the old PM has ended.
        adopt['pid_started'] = '1'
        pm.atomic(self.directory() / 'adopt.json', adopt)
        self.start()
        self.assertIn(['--session', 'claude', 'action', 'close-tab-by-id', '3'], self.calls())

    def test_repair_never_closes_a_meeting_adoption_whose_process_runs(self):
        self.add_tab('squad-pm-old', 3)
        path = self.meeting_record()
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, 'squad start --repair'):
                self.start()
        # Its runner still runs with the start time seen at adoption: nothing proves it ended.
        with self.assertRaisesRegex(ValueError, 'did not close tab squad-pm-old'):
            self.start(repair=True)
        self.never_touched()
        record = pm.read(path)
        record['status'] = 'interrupted'   # what the runner writes once Claude Code exits
        pm.atomic(path, record)
        self.start()
        self.assertIn(['--session', 'claude', 'action', 'close-tab-by-id', '3'], self.calls())
        self.assertEqual(self.record('work')['session_id'], '33333333-3333-4333-8333-333333333333')
        self.assertFalse((self.directory() / 'adopt.json').exists())

    def test_adopted_session_resumed_as_work(self):
        self.add_tab('squad-pm-old', 3)
        path = self.meeting_record()
        with self.assertRaises(ValueError):
            self.start()
        # The Decider types /exit: the old PM's process is gone, its tab is left behind.
        record = pm.read(path)
        record['pid'] = DEAD_PID
        pm.atomic(path, record)
        self.start()
        self.assertIn(['--session', 'claude', 'action', 'close-tab-by-id', '3'], self.calls())
        work = self.record('work')
        self.assertTrue(work['resume'])
        self.assertEqual(work['session_id'], '33333333-3333-4333-8333-333333333333')
        self.assertEqual(pm.read(path)['status'], 'completed')
        self.assertEqual(pm.read(path)['reason'], 'adopted as the work session')
        self.assertFalse((self.directory() / 'adopt.json').exists())


# A stand-in for the shell of a tab: it runs a stand-in for Claude Code, prints its pid, and
# once that ends sits idle (SHELL_IDLE) or starts another program (SHELL_BUSY).
SHELL_IDLE = ('import subprocess, sys, time\nc = subprocess.Popen(["sleep", "300"])\nprint(c.pid, flush=True)\n'
              'c.wait()\ntime.sleep(300)\n')
SHELL_BUSY = SHELL_IDLE.replace('time.sleep(300)', 'd = subprocess.Popen(["sleep", "300"])\ntime.sleep(300)')


class FailClosed(Fixture):
    """Squad never closes, restarts or types into a conversation it did not start, and never
    ends up with two work conversations on one board; when unsure it refuses and names the tab."""

    activity, never_touched, meeting_record = Legacy.activity, Legacy.never_touched, Legacy.meeting_record

    def shell(self, code=SHELL_IDLE):
        """(shell pid, harness pid, harness start time)."""
        proc = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, text=True)
        harness = int(proc.stdout.readline())
        self.addCleanup(lambda: [subprocess.run(['kill', str(harness)], capture_output=True), proc.kill(), proc.wait()])
        return proc.pid, harness, pm.pid_started(harness)

    def exit_harness(self, harness):
        """/exit: the stand-in for Claude Code ends and its shell reaps it."""
        os.kill(harness, 9)   # SIGKILL: an earlier test may leave SIGTERM ignored, which children inherit
        deadline = time.monotonic() + 10
        while Path('/proc/%d' % harness).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(Path('/proc/%d' % harness).exists(), 'the stand-in conversation did not end')

    # --- 1. closing fails closed ---------------------------------------------------------

    def test_repair_never_closes_a_management_tab_whose_record_names_no_process(self):
        # Claude Code run under another process name (node): its hooks found no harness process.
        self.add_tab('board', 8)
        self.activity(108, '99999999-9999-4999-8999-999999999999', harness_pid=None, harness_started=None)
        for repair in (False, True):
            with self.assertRaisesRegex(ValueError, 'did not start.*tab board'):
                self.start(repair=repair)
        self.never_touched()

    def test_repair_never_closes_a_management_tab_with_no_activity_record(self):
        # Hooks older than 0.8.0 wrote no record: nothing proves the tab's conversation ended.
        self.add_tab('board', 8)
        with self.assertRaisesRegex(ValueError, 'did not close tab board.*close tab board yourself'):
            self.start(repair=True)
        self.never_touched()

    def test_repair_closes_a_management_tab_once_every_record_in_it_has_ended(self):
        self.add_tab('board', 8)
        self.activity(108, '99999999-9999-4999-8999-999999999999', ended_at=9)
        self.activity(108, '88888888-8888-4888-8888-888888888888', harness_pid=DEAD_PID, started_at=1)
        self.start(repair=True)
        self.assertEqual([c[-1] for c in self.actions('close-tab-by-id')], ['8'])

    def test_an_older_open_record_in_the_tab_still_counts(self):
        # Not only the newest record: any record in the tab's panes that has not ended.
        self.add_tab('board', 8)
        self.activity(108, '99999999-9999-4999-8999-999999999999', ended_at=9, started_at=50)
        self.activity(108, '88888888-8888-4888-8888-888888888888', harness_pid=None, started_at=1)
        with self.assertRaisesRegex(ValueError, 'did not start.*tab board'):
            self.start(repair=True)
        self.never_touched()

    # --- 2. the switch-over resumes the right conversation --------------------------------

    def test_a_stale_adoption_is_rewritten_for_the_conversation_found(self):
        self.add_tab('lead', 7)
        pm.atomic(self.directory() / 'adopt.json', {
            'source': 'tab', 'tab': 'lead', 'tab_id': 7, 'zellij_session': 'claude', 'session_id': 'old-old',
            'harness_pid': DEAD_PID, 'harness_started': '1', 'at': 1})
        self.activity(107, '44444444-4444-4444-8444-444444444444')
        with self.assertRaisesRegex(ValueError, 'did not start'):
            self.start()
        self.assertEqual(pm.read(self.directory() / 'adopt.json')['session_id'],
                         '44444444-4444-4444-8444-444444444444')

    def test_a_meeting_adoption_is_kept_only_while_it_has_not_ended(self):
        self.add_tab('lead', 7)
        path = self.meeting_record()
        pm.atomic(self.directory() / 'adopt.json', {
            'source': 'meeting', 'meeting_record': str(path), 'tab': 'squad-pm-old', 'tab_id': None,
            'zellij_session': 'claude', 'session_id': '33333333-3333-4333-8333-333333333333',
            'pid_started': own_start(), 'at': 1})
        self.activity(107, '44444444-4444-4444-8444-444444444444')
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(pm.read(self.directory() / 'adopt.json')['source'], 'meeting')
        record = pm.read(path)
        record['status'] = 'interrupted'
        pm.atomic(path, record)
        with self.assertRaises(ValueError):
            self.start()
        adopt = pm.read(self.directory() / 'adopt.json')
        self.assertEqual((adopt['source'], adopt['session_id']), ('tab', '44444444-4444-4444-8444-444444444444'))

    # --- 3. a hand-started conversation in a tab of another name --------------------------

    def test_a_conversation_in_a_tab_of_another_name_is_refused_and_named(self):
        self.add_tab('notes', 9)
        self.activity(109, '77777777-7777-4777-8777-777777777777', role=None)
        for repair in (False, True):
            with self.assertRaisesRegex(ValueError, 'tab notes'):
                self.start(repair=repair)
        self.never_touched()

    def test_a_conversation_elsewhere_is_named_with_the_role_tabs_in_one_message(self):
        self.add_tab('lead', 7)
        self.add_tab('notes', 9)
        self.activity(107, '44444444-4444-4444-8444-444444444444')
        self.activity(109, '77777777-7777-4777-8777-777777777777', harness_pid=None, harness_started=None)
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertIn('tab lead', str(caught.exception))
        self.assertIn('tab notes', str(caught.exception))
        self.never_touched()

    def test_records_that_are_not_such_a_conversation_are_not_refused(self):
        self.add_tab('notes', 9)
        self.add_tab('gone', 10)
        sid = '22222222-2222-4222-8222-222222222222'
        self.put_record('work', session_id=sid)
        self.activity(109, '77777777-7777-4777-8777-777777777777', ended_at=9)             # it ended
        self.activity(109, '66666666-6666-4666-8666-666666666666', harness_pid=DEAD_PID)   # its process is gone
        self.activity(109, sid, started_at=1)                                               # a role record holds it
        self.activity(109, '55555555-5555-4555-8555-555555555555', role='work')            # a role's own
        self.activity(199, '12121212-1212-4212-8212-121212121212')                          # its pane is gone
        self.activity(109, '13131313-1313-4313-8313-131313131313', cwd='/somewhere/else')  # another project
        self.start()
        self.assertEqual(sorted(t['name'] for t in self.tabs()), ['Tab #1', 'board', 'gone', 'lead', 'notes'])

    def test_one_session_does_not_look_in_other_tabs(self):
        self.write_settings(pm_sessions='one')
        self.add_tab('notes', 9)
        self.activity(109, '77777777-7777-4777-8777-777777777777', role=None)
        self.start()
        self.assertEqual(self.record('single')['tab'], 'lead')

    # --- 4. the refusal points to the guide's list --------------------------------------

    def test_the_refusal_points_to_the_before_you_exit_list(self):
        self.add_tab('lead', 7)
        self.activity(107, '44444444-4444-4444-8444-444444444444')
        with self.assertRaisesRegex(ValueError, 'Before you type /exit'):
            self.start()
        guide = (ROOT / 'docs/guides/migration.md').read_text()
        self.assertIn('Before you type /exit', guide)

    # --- 5. notes -----------------------------------------------------------------------

    def test_own_live_work_session_is_ours_after_its_session_id_changes(self):
        # /clear gives our own work session a new session id in the same process.
        self.add_tab('lead', 7)
        self.add_tab('board', 8)
        self.put_record('work', tab_id=7, session_id='22222222-2222-4222-8222-222222222222', **self.live())
        self.put_record('management', tab_id=8, session_id='11111111-1111-4111-8111-111111111111', **self.live())
        self.activity(107, '55555555-5555-4555-8555-555555555555', started_at=50)
        result = self.start()
        self.assertEqual({r['role']: r['action'] for r in result['roles']}, {'work': 'kept', 'management': 'kept'})
        self.assertFalse((self.directory() / 'adopt.json').exists())

    def test_a_child_of_our_own_live_session_is_ours(self):
        self.write_settings(pm_sessions='one')
        self.add_tab('lead', 7)
        self.put_record('single', tab_id=7, session_id='22222222-2222-4222-8222-222222222222', **self.live())
        child = subprocess.Popen(['sleep', '300'])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        self.activity(107, '55555555-5555-4555-8555-555555555555', harness_pid=child.pid,
                      harness_started=pm.pid_started(child.pid))
        result = self.start()
        self.assertEqual([r['action'] for r in result['roles']], ['kept'])

    def test_a_process_that_is_not_ours_in_our_live_tab_is_refused(self):
        self.write_settings(pm_sessions='one')
        self.add_tab('lead', 7)
        self.put_record('single', tab_id=7, session_id='22222222-2222-4222-8222-222222222222', **self.live())
        self.activity(107, '55555555-5555-4555-8555-555555555555', harness_pid=os.getppid(),
                      harness_started=pm.pid_started(os.getppid()))
        with self.assertRaisesRegex(ValueError, 'did not start.*tab lead'):
            self.start()
        self.never_touched()

    def adopted(self, code):
        """A hand-started work conversation in lead, refused once and then ended with /exit."""
        self.add_tab('lead', 7)
        shell, harness, when = self.shell(code)
        sid = '44444444-4444-4444-8444-444444444444'
        self.activity(107, sid, harness_pid=harness, harness_started=when)
        with self.assertRaises(ValueError):
            self.start(role='work')
        self.assertEqual(pm.read(self.directory() / 'adopt.json')['shell_pid'], shell)
        self.exit_harness(harness)
        self.activity(107, sid, harness_pid=harness, harness_started=when, ended_at=9)
        return sid

    def test_an_ended_adoption_with_an_idle_shell_is_closed_and_resumed(self):
        sid = self.adopted(SHELL_IDLE)
        self.start(role='work')
        self.assertEqual([c[-1] for c in self.actions('close-tab-by-id')], ['7'])
        self.assertEqual(self.record('work')['session_id'], sid)

    def test_an_ended_adoption_is_not_closed_while_something_else_runs_in_its_shell(self):
        self.adopted(SHELL_BUSY)
        deadline = time.monotonic() + 10
        while not pm.shell_busy(pm.read(self.directory() / 'adopt.json')) and time.monotonic() < deadline:
            time.sleep(0.05)
        for repair in (False, True):
            with self.assertRaisesRegex(ValueError, 'did not close tab lead.*runs there'):
                self.start(role='work', repair=repair)
        self.never_touched()

    def test_realistic_switch_over_with_the_shells_left_open(self):
        self.add_tab('lead', 7)
        self.add_tab('board', 8)
        shell, harness, when = self.shell()
        work_sid, board_sid = '44444444-4444-4444-8444-444444444444', '99999999-9999-4999-8999-999999999999'
        self.activity(107, work_sid, harness_pid=harness, harness_started=when)
        self.activity(108, board_sid)
        with self.assertRaisesRegex(ValueError, 'tab lead and in tab board'):
            self.start()
        self.never_touched()
        # /exit in both; both shells stay open.
        self.exit_harness(harness)
        self.activity(107, work_sid, harness_pid=harness, harness_started=when, ended_at=9)
        self.activity(108, board_sid, ended_at=9)
        # The management tab is not the one squad start recorded: refused before anything closes.
        with self.assertRaisesRegex(ValueError, 'management session is ambiguous.*--repair'):
            self.start()
        self.never_touched()
        self.start(repair=True)
        self.assertEqual(sorted(c[-1] for c in self.actions('close-tab-by-id')), ['7', '8'])
        work = self.record('work')
        self.assertTrue(work['resume'])
        self.assertEqual(work['session_id'], work_sid)
        self.assertFalse(self.record('management')['resume'])
        self.assertEqual(sorted(t['name'] for t in self.tabs()), ['Tab #1', 'board', 'lead'])


class OneSession(Fixture):
    settings_values = {'pm_sessions': 'one'}

    def test_one_is_a_single_session(self):
        result = self.start()
        self.assertEqual(result['mode'], 'one')
        self.assertEqual([r['role'] for r in result['roles']], ['single'])
        self.assertEqual([t['name'] for t in self.tabs()], ['Tab #1', 'lead'])
        self.assertIsNone(self.record('management'))
        self.assertIsNone(self.record('work'))

    def test_one_session_uses_launcher_in_conductor_tab_not_meeting(self):
        with patch.object(meeting, 'launch', side_effect=AssertionError('meeting.py launched the PM')):
            coordinator.launch(self.config(), 'claude-code', 'delivery')
        tab = self.tabs()[-1]
        self.assertEqual(tab['name'], 'lead')
        self.assertEqual(tab['command'][1:3], [str(PLUGIN.resolve() / 'scripts/pm_sessions.py'), '_run'])
        self.assertEqual(tab['command'][3], 'single')
        argv = pm.argv(self.record('single'))
        for flag in ('--remote-control', '--append-system-prompt-file', '--settings'):
            self.assertNotIn(flag, argv)
        self.assertIn('Requested conversation: delivery', argv[-1])
        self.assertIn('skills/project-manager/SKILL.md', argv[-1])
        self.assertFalse(meeting.namespace(self.config(), 'claude-code').exists())


class Preflight(Fixture):
    def test_zellij_missing_gives_install_hint(self):
        (self.bin / 'zellij').unlink()
        with self.assertRaisesRegex(ValueError, 'Install zellij: see https://zellij.dev/documentation/installation'):
            self.start()
        self.assertFalse(self.directory().exists())

    def test_unaccepted_bypass_refused_with_fix(self):
        self.write_settings(pm_sessions='two', work_permission_mode='bypassPermissions')
        with self.assertRaisesRegex(ValueError, 'Run `claude --permission-mode bypassPermissions` once in this '
                                                'folder and accept, or unset work_permission_mode'):
            self.start()
        self.assertEqual(self.actions('new-tab'), [])
        (self.home / '.claude').mkdir()
        (self.home / '.claude/settings.json').write_text(json.dumps({'skipDangerousModePermissionPrompt': True}))
        self.start()
        argv = pm.argv(self.record('work'))
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'bypassPermissions')

    def test_old_claude_refused(self):
        os.environ['FAKE_CLAUDE_VERSION'] = '2.1.200 (Claude Code)'
        with self.assertRaisesRegex(ValueError, '2.1.236'):
            self.start()

    def test_start_releases_own_hold_prints_foreign_hold(self):
        hold = self.base / 'scratch/conductor.hold'
        hold.parent.mkdir(parents=True)
        hold.write_text(json.dumps({'reason': 'stopped', 'until': None, 'set_by': 'squad-stop'}))
        result = self.start(background=True)
        self.assertFalse(hold.exists())
        self.assertIn('Released the conductor hold', ' '.join(result['notes']))
        hold.write_text(json.dumps({'reason': 'waiting for the Decider', 'until': None}))
        result = self.start(background=True)
        self.assertTrue(hold.exists())
        notes = ' '.join(result['notes'])
        self.assertIn('still in force: waiting for the Decider', notes)
        self.assertIn('squad.sh release', notes)


class Hook(Fixture):
    def hook(self, payload, role='management', launch=None, socket=None):
        env = {k: v for k, v in os.environ.items()}
        env.update(SQUAD_PM_ROLE=role, SQUAD_PM_LAUNCH=launch or self.record(role)['launch_id'],
                   SQUAD_SETTINGS=str(self.settings_file), PYTHONDONTWRITEBYTECODE='1')
        if socket:
            env['CLAUDE_CODE_MESSAGING_SOCKET'] = socket
        out = subprocess.run([sys.executable, str(PLUGIN / 'scripts/pm_sessions.py'), '_hook'],
                             input=json.dumps(payload), text=True, capture_output=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_hook_ignores_inherited_role_variable(self):
        self.start()
        self.assertEqual(self.hook({'session_id': '55555555-5555-4555-8555-555555555555'}), '')
        sid = self.record('management')['session_id']
        self.assertEqual(self.hook({'session_id': sid}, launch='another-launch'), '')
        self.assertEqual(self.hook({}), '')
        self.assertEqual(self.hook('not an object'), '')
        self.assertIsNone(self.record('management')['hook_seen_at'])

    def test_hook_stamps_seen_and_socket(self):
        self.start()
        record = self.record('management')
        out = self.hook({'session_id': record['session_id'], 'source': 'startup'}, socket='/run/inbox.sock')
        names = pm.names(self.config())
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn('management', out)
        self.assertIn(names['work'], out)
        self.assertIn(str(self.directory() / 'briefing.md'), out)
        record = self.record('management')
        self.assertIsNotNone(record['hook_seen_at'])
        self.assertEqual(record['messaging_socket'], '/run/inbox.sock')


    def test_hook_fails_open_when_the_lock_is_held(self):
        import fcntl
        self.start()
        record = self.record('management')
        with (self.directory() / 'lock').open('a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            env = {k: v for k, v in os.environ.items()}
            env.update(SQUAD_PM_ROLE='management', SQUAD_PM_LAUNCH=record['launch_id'],
                       SQUAD_SETTINGS=str(self.settings_file), PYTHONDONTWRITEBYTECODE='1',
                       SQUAD_PM_HOOK_LOCK_WAIT='0.3')
            begun = time.monotonic()
            out = subprocess.run([sys.executable, str(PLUGIN / 'scripts/pm_sessions.py'), '_hook'],
                                 input=json.dumps({'session_id': record['session_id']}), text=True,
                                 capture_output=True, env=env, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, '')
        self.assertLess(time.monotonic() - begun, 10)
        self.assertIsNone(self.record('management')['hook_seen_at'])


class SessionHooks(Fixture):
    """The session-start and session-end hooks never rename a launched role's tab."""
    def run_hook(self, name, role):
        (self.bin / 'gh').write_text('#!/bin/sh\nexit 1\n')
        (self.bin / 'gh').chmod(0o755)
        env = {k: v for k, v in os.environ.items()}
        env.update(ZELLIJ='0', ZELLIJ_SESSION_NAME='claude', ZELLIJ_PANE_ID='0', SQUAD_SETTINGS=str(self.settings_file),
                   CLAUDE_PLUGIN_ROOT=str(PLUGIN), PYTHONDONTWRITEBYTECODE='1')
        if role:
            env.update(SQUAD_PM_ROLE=role, SQUAD_PM_LAUNCH='some-launch')
        out = subprocess.run(['bash', str(PLUGIN / 'hooks/scripts' / name)], input='{}', text=True,
                             capture_output=True, env=env, cwd=str(self.project), timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_session_start_skips_rename_for_role(self):
        out = self.run_hook('session-start.sh', 'single')
        self.assertIn('quota:', out)
        self.assertFalse(any('rename-tab' in c for c in self.calls()))
        self.run_hook('session-end.sh', 'single')
        self.assertFalse(any('undo-rename-tab' in c for c in self.calls()))
        # A session that is no role still names its own tab with one session, as before.
        self.write_settings(pm_sessions='one')
        self.run_hook('session-start.sh', None)
        self.assertTrue(any('rename-tab' in c for c in self.calls()))
        self.run_hook('session-end.sh', None)
        self.assertTrue(any('undo-rename-tab' in c for c in self.calls()))


class DryRun(Fixture):
    def test_dry_run_prints_the_plan_and_touches_nothing(self):
        plan = self.start(dry_run=True)
        self.assertEqual(plan['action'], 'dry-run')
        self.assertEqual([r['role'] for r in plan['roles']], ['work', 'management'])
        self.assertEqual([r['tab'] for r in plan['roles']], ['lead', 'board'])
        for role in plan['roles']:
            self.assertEqual(role['argv'][0], 'claude')
            self.assertIn('SQUAD_PM_ROLE', role['env']['set'])
            self.assertIn('CLAUDECODE', role['env']['unset'])
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.directory().exists())
        self.write_settings(pm_sessions='one')
        plan = self.start(dry_run=True)
        self.assertEqual([r['role'] for r in plan['roles']], ['single'])


if __name__ == '__main__':
    unittest.main()
