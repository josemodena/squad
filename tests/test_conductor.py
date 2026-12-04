"""The conductor with the Project Manager as two conversations (Claude Code).

conductor.sh runs against the fake zellij and claude of test_pm_sessions, so no
real multiplexer, model or timer is touched. A role is live while the process
its record names runs: the tests name their own process for a live one.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pm_sessions import DEAD_PID, FAKE_CLAUDE, FAKE_ZELLIJ, own_start  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'plugins/claude-code/squad/scripts'
HANDOVER = ('<!-- handover -->\n\n## Agents in flight\n\nNone.\n\n## Next actions in order\n\ndo a thing\n\n'
            '## Waits\n\nNone.\n')
# conductor.sh's own `list-sessions --short` prints the names alone, exited ones included.
SHORT = r'''
import json, os, sys
if sys.argv[1:] == ['list-sessions', '--short']:
    names = list(json.load(open(os.environ['FAKE_ZELLIJ_STATE']))['sessions'])
    print('\n'.join(names) if names else 'No active zellij sessions found.')
    sys.exit(0 if names else 1)
'''
SID = {'work': '22222222-2222-4222-8222-222222222222', 'management': '11111111-1111-4111-8111-111111111111',
       'single': '33333333-3333-4333-8333-333333333333'}


class Conductor(unittest.TestCase):
    mode = 'two'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        for name, body in (('zellij', SHORT + FAKE_ZELLIJ), ('claude', FAKE_CLAUDE)):
            (self.bin / name).write_text('#!' + sys.executable + '\n' + body)
            (self.bin / name).chmod(0o755)
        self.project = self.base / 'project'
        (self.project / '.claude').mkdir(parents=True)
        (self.base / 'home').mkdir()
        self.scratch = self.base / 'scratch'
        self.pm = self.scratch / 'runtime/pm'
        self.pm.mkdir(parents=True)
        self.log = self.base / 'fake.log'
        self.log.touch()
        self.settings = self.project / '.claude/squad.local.md'
        self.settings.write_text('---\nrepository: example/project\nscratch_root: %s\nconductor_tab: lead\n'
                                 'conductor_session: claude\ncontinuation_mode: legacy\npm_sessions: %s\n'
                                 'project_manager_model: opus\n---\n' % (self.scratch, self.mode))
        self.zellij({'claude': {'tabs': [{'id': 0, 'name': 'Tab #1', 'pane': 0}], 'clients': []}})

    def zellij(self, sessions=None):
        path = self.base / 'zellij.json'
        if sessions is not None:
            path.write_text(json.dumps({'sessions': sessions, 'next': 20}))
        return json.loads(path.read_text())

    def role(self, role, live, tab_id=None, **values):
        record = {'schema': 1, 'role': role, 'launch_id': 'old', 'session_id': SID[role],
                  'name': 'project-0000-' + ('board' if role == 'management' else 'work'),
                  'tab': 'board' if role == 'management' else 'lead', 'tab_id': tab_id, 'zellij_session': 'claude',
                  'project': str(self.project), 'status': 'running', 'started_at': 1.0, 'hook_seen_at': 2.0,
                  'pid': os.getpid() if live else DEAD_PID, 'pid_started': own_start() if live else '1'}
        record.update(values)
        (self.pm / (role + '.json')).write_text(json.dumps(record))

    def run_conductor(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('SQUAD_', 'CLAUDE', 'ZELLIJ'))}
        env.update(PATH=str(self.bin) + os.pathsep + env['PATH'], HOME=str(self.base / 'home'),
                   FAKE_LOG=str(self.log), FAKE_ZELLIJ_STATE=str(self.base / 'zellij.json'),
                   SQUAD_SETTINGS=str(self.settings), SQUAD_PROJECT_DIR=str(self.project),
                   SQUAD_SCRATCH_ROOT=str(self.scratch), SQUAD_CONDUCTOR_COOLDOWN='0',
                   SQUAD_CONDUCTOR_QUOTA='run', SQUAD_CONDUCTOR_HANDOVER=HANDOVER, SQUAD_PM_SETTLE='0.1')
        env.update(extra)
        subprocess.run(['bash', str(SCRIPTS / 'conductor.sh'), '--issue', '99'], cwd=self.project, env=env,
                       capture_output=True, text=True, timeout=120)
        log = self.scratch / 'conductor.log'
        return log.read_text() if log.exists() else ''

    def calls(self):
        lines = [json.loads(line) for line in self.log.read_text().splitlines() if line]
        return [line[1:] for line in lines if line[0] == 'zellij']

    def new_tabs(self):
        return [c for c in self.calls() if c[3:4] == ['new-tab'] and '--help' not in c]

    def test_restores_missing_management_with_resume_in_background(self):
        state = self.zellij()
        state['sessions']['claude']['tabs'].append({'id': 5, 'name': 'lead', 'pane': 105})
        state['sessions']['claude']['clients'] = [{'id': 1, 'pane': 105}]
        self.zellij(state['sessions'])
        self.role('work', live=True, tab_id=5)
        self.role('management', live=False, tab_id=6)
        out = self.run_conductor()
        [opened] = self.new_tabs()
        self.assertEqual(opened[opened.index('--name') + 1], 'board')
        self.assertEqual(opened[opened.index('_run') + 1], 'management')
        record = json.loads((self.pm / 'management.json').read_text())
        self.assertTrue(record['resume'])
        self.assertEqual(record['session_id'], SID['management'])
        self.assertIsNone(record['prompt'])
        # Never focuses: the attached client is put back on the tab it was on.
        self.assertIn(['--session', 'claude', 'action', 'go-to-tab-name', 'lead'], self.calls())
        self.assertFalse([c for c in self.calls() if c[:1] == ['attach'] and '--create-background' not in c])
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertIn('management session reopened in tab board', out)

    def test_resurrects_exited_session_before_reading_tabs(self):
        self.zellij({'claude': {'exited': True, 'clients': [],
                                'tabs': [{'id': 0, 'name': 'lead', 'pane': 0}, {'id': 1, 'name': 'board', 'pane': 1}]}})
        self.role('work', live=False, tab_id=3)
        self.role('management', live=False, tab_id=4)
        out = self.run_conductor()
        calls = self.calls()
        reads = [i for i, c in enumerate(calls) if c[:2] == ['--session', 'claude'] and
                 c[3] in ('list-panes', 'query-tab-names')]
        attach = calls.index(['attach', '--create-background', 'claude'])
        self.assertTrue(reads and attach < reads[0], calls)
        self.assertIn('started', out)
        self.assertNotIn('could not read the tabs', out)
        self.assertEqual(sorted(t['name'] for t in self.zellij()['sessions']['claude']['tabs']), ['board', 'lead'])
        for role in ('work', 'management'):
            self.assertTrue(json.loads((self.pm / (role + '.json')).read_text())['resume'], role)

    def test_no_restore_under_hold(self):
        self.role('work', live=True, tab_id=5)
        self.role('management', live=False, tab_id=6)
        (self.scratch / 'conductor.hold').write_text(json.dumps({'reason': 'the decider is away', 'until': None}))
        out = self.run_conductor()
        self.assertIn('hold: the decider is away', out)
        self.assertEqual(len(out.splitlines()), 1, out)
        self.assertEqual(self.new_tabs(), [])
        self.assertFalse([c for c in self.calls() if c[:1] == ['attach']])

    def test_start_block_uses_background(self):
        for mode in ('two', 'one'):
            with self.subTest(mode=mode):
                self.settings.write_text(self.settings.read_text().replace('pm_sessions: two', 'pm_sessions: ' + mode)
                                         .replace('pm_sessions: one', 'pm_sessions: ' + mode))
                for path in self.pm.glob('*.json'):
                    path.unlink()
                self.zellij({'claude': {'tabs': [{'id': 0, 'name': 'Tab #1', 'pane': 0}],
                                        'clients': [{'id': 1, 'pane': 0}]}})
                self.log.write_text('')
                (self.scratch / 'conductor.log').unlink(missing_ok=True)
                out = self.run_conductor()
                self.assertIn('started', out)
                self.assertIn('"action": "opened"', out)
                self.assertNotIn('"attach"', out)
                # Seen in the real run: the launcher's JSON went into the log over 25 lines.
                self.assertEqual(len(out.splitlines()), 1, out)
                self.assertTrue(self.new_tabs())
                # The client is returned to its tab: nothing focuses the new one.
                self.assertEqual([c for c in self.calls() if c[3:4] == ['go-to-tab-name']][-1][-1], 'Tab #1')

    def no_conductor_session(self):
        self.settings.write_text(self.settings.read_text().replace('conductor_session: claude\n', ''))

    def test_restore_goes_to_the_work_records_session(self):
        # squad start inside the Decider's own zellij session, with no conductor_session set.
        self.no_conductor_session()
        self.zellij({'other': {'tabs': [{'id': 5, 'name': 'lead', 'pane': 105}], 'clients': [{'id': 1, 'pane': 105}]}})
        self.role('work', live=True, tab_id=5, zellij_session='other')
        self.role('management', live=False, tab_id=6, zellij_session='other')
        out = self.run_conductor()
        self.assertIn('management session reopened', out)
        self.assertEqual(list(self.zellij()['sessions']), ['other'])
        self.assertEqual(sorted(t['name'] for t in self.zellij()['sessions']['other']['tabs']), ['board', 'lead'])
        self.assertEqual(json.loads((self.pm / 'management.json').read_text())['zellij_session'], 'other')

    def test_dead_work_is_started_in_its_records_session(self):
        self.no_conductor_session()
        self.zellij({'other': {'exited': True, 'clients': [],
                               'tabs': [{'id': 5, 'name': 'lead', 'pane': 105}, {'id': 6, 'name': 'board', 'pane': 106}]}})
        self.role('work', live=False, tab_id=5, zellij_session='other')
        self.role('management', live=False, tab_id=6, zellij_session='other')
        out = self.run_conductor()
        self.assertIn('started', out)
        self.assertEqual(list(self.zellij()['sessions']), ['other'])
        self.assertEqual(sorted(t['name'] for t in self.zellij()['sessions']['other']['tabs']), ['board', 'lead'])
        for role in ('work', 'management'):
            self.assertEqual(json.loads((self.pm / (role + '.json')).read_text())['zellij_session'], 'other', role)

    def test_one_mode_ignores_a_stale_records_session(self):
        # A single record left from a squad start in session X, and a PM later started by hand
        # in the default session: the tick must not look in X and start a second one there.
        self.settings.write_text(self.settings.read_text().replace('pm_sessions: two', 'pm_sessions: one')
                                 .replace('conductor_session: claude\n', ''))
        self.zellij({'claude': {'tabs': [{'id': 5, 'name': 'lead', 'pane': 105}], 'clients': []}})
        self.role('single', live=False, tab_id=5, zellij_session='X', tab='lead')
        out = self.run_conductor()
        self.assertEqual(list(self.zellij()['sessions']), ['claude'], out)
        self.assertEqual(self.new_tabs(), [], out)
        self.assertNotIn("session 'X'", out)

    def test_young_launch_is_left_to_finish(self):
        self.role('work', live=False, tab_id=5, status='launching', pid=None, started_at=__import__('time').time())
        out = self.run_conductor()
        self.assertIn('is still starting', out)
        self.assertEqual(self.new_tabs(), [])


if __name__ == '__main__':
    unittest.main()
