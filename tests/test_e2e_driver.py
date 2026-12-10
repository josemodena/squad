"""The two-sessions end-to-end driver's own logic: which checks run, the exit code, its settings,
the refusal before launch and the cleaning on every exit path.

The driver itself is opt-in and needs real zellij and Claude Code; these tests
import it and call its parts with a fake zellij on PATH and plain sleeping
processes standing in for Claude Code. No Claude Code or zellij session is started.
"""
from contextlib import redirect_stdout
import importlib
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def driver():
    # The driver scrubs ZELLIJ, CLAUDE and SQUAD variables when imported: keep ours.
    with patch.dict(os.environ):
        sys.path.insert(0, str(ROOT / 'tests/e2e'))
        try:
            return importlib.import_module('two_sessions')
        finally:
            sys.path.remove(str(ROOT / 'tests/e2e'))


class Selection(unittest.TestCase):
    def setUp(self):
        self.d = driver()

    def test_only_runs_the_named_checks(self):
        self.assertEqual(self.d.requested(['--only', '3']), {'3'})
        self.assertEqual(self.d.requested(['--only', '2,6']), {'2', '6'})
        self.assertEqual(self.d.requested([]), {'1', '2', '3', '4', '5', '6', '7'})
        self.assertEqual(self.d.requested(['--fresh-home-only']), {'7'})
        self.assertEqual(self.d.requested(['--skip-fresh-home']), {'1', '2', '3', '4', '5', '6'})
        with self.assertRaises(SystemExit):
            self.d.requested(['--only', '9'])

    def test_the_steps_for_a_selection(self):
        names = lambda wanted: [s.__name__ for s in self.d.steps_for(wanted)]  # noqa: E731
        # Start opens the sessions every later check needs; check 7 needs none of them.
        self.assertEqual(names({'3'}), ['check_start', 'check_question'])
        self.assertEqual(names({'5'}), ['check_start', 'check_status'])
        # The relay check sends a report of its own: it needs no STATUS, so no working day.
        self.assertEqual(names({'2'}), ['check_start', 'check_relay'])
        self.assertEqual(names({'7'}), ['check_fresh_home'])
        self.assertEqual(names({'1'}), ['check_start'])

    def test_a_requested_check_never_reached_fails_the_run(self):
        results = {'1': {'status': 'passed', 'seen': ''}}
        code, missing = self.d.outcome({'1', '3'}, results)
        self.assertEqual((code, missing), (1, ['3']))
        self.assertEqual(results['3']['status'], 'not reached')
        self.assertEqual(self.d.outcome({'1'}, {'1': {'status': 'passed', 'seen': ''}}), (0, []))
        # Check 4 reports as 4a and 4b; a check reported not reached fails too.
        self.assertEqual(self.d.outcome({'4'}, {'4a': {'status': 'passed'}, '4b': {'status': 'passed'}}), (0, []))
        self.assertEqual(self.d.outcome({'2'}, {'2': {'status': 'not reached'}})[0], 1)
        self.assertEqual(self.d.outcome({'2'}, {'2': {'status': 'failed'}})[0], 1)
        self.assertEqual(self.d.outcome({'7'}, {'7': {'status': 'walked'}}), (0, []))


class Settings(unittest.TestCase):
    def setUp(self):
        self.d = driver()

    def test_no_third_party_plugin_is_named(self):
        text = (ROOT / 'tests/e2e/two_sessions.py').read_text()
        self.assertNotIn('@', ''.join(line for line in text.splitlines() if 'enabledPlugins' in line))
        self.assertIsNone(self.d.project_settings({}))
        self.assertEqual(self.d.project_settings({'E2E_DISABLE_PLUGINS': 'one@market, two@other'}),
                         {'enabledPlugins': {'one@market': False, 'two@other': False}})

    def test_a_process_environment_is_read_from_proc(self):
        child = subprocess.Popen(['sleep', '30'], env={'ENABLE_CLAUDEAI_MCP_SERVERS': 'false', 'PATH': '/usr/bin:/bin'})
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertEqual(self.d.process_env(child.pid).get('ENABLE_CLAUDEAI_MCP_SERVERS'), 'false')
        self.assertEqual(self.d.process_env(None), {})

    def test_stop_is_settled_when_status_shows_no_role_live(self):
        live = 'work: tab w, name p-work, live, idle, last turn none, relay nothing unacked, Remote Control off'
        dead = live.replace(', live,', ', dead,')
        self.assertEqual(self.d.still_live(live + '\n' + dead.replace('work:', 'management:')), ['work'])
        self.assertEqual(self.d.still_live(dead), [])



# A zellij that knows only the session list: list-sessions, kill-session, delete-session; every call logged.
FAKE_ZELLIJ = textwrap.dedent('''
    import json, os, sys
    state_path, log = os.environ['FAKE_ZELLIJ_STATE'], os.environ['FAKE_ZELLIJ_LOG']
    args = sys.argv[1:]
    with open(log, 'a') as f:
        f.write(json.dumps(args) + '\\n')
    state = json.load(open(state_path))
    if args[:1] == ['list-sessions']:
        if not state:
            print('No active zellij sessions found.', file=sys.stderr)
            sys.exit(1)
        for name in state:
            print(name + ' [Created 1h ago]')
    elif args[:1] in (['kill-session'], ['delete-session']):
        name = args[-1]
        if name not in state:
            sys.exit(1)
        state.remove(name)
        json.dump(state, open(state_path, 'w'))
''')


def quiet_plan():
    """A dry-run plan of squad start with both sessions quiet, in the launcher's own shape."""
    return {'roles': [
        {'role': 'work', 'argv': ['claude', '-n', 'e2e-abcdef-work', '--settings', json.dumps(
            {'crossSessionInbound': 'accept', 'remoteControlAtStartup': False, 'agentPushNotifEnabled': False,
             'disableClaudeAiConnectors': True}),
            'prompt'], 'env': {'set': {'ENABLE_CLAUDEAI_MCP_SERVERS': 'false'}}},
        {'role': 'management', 'argv': ['claude', '-n', 'e2e-abcdef-board', '--settings', '/x/management-settings.json',
                                        'Greet'], 'env': {'set': {'ENABLE_CLAUDEAI_MCP_SERVERS': 'false'}}}],
        'management_settings': {'crossSessionInbound': 'accept', 'remoteControlAtStartup': False,
                                'agentPushNotifEnabled': False, 'disableClaudeAiConnectors': True}}


class Refusal(unittest.TestCase):
    def setUp(self):
        self.d = driver()

    def test_a_quiet_plan_passes(self):
        self.assertEqual(self.d.refusal(quiet_plan()), [])

    def test_remote_control_or_push_on_either_session_is_refused(self):
        def changed(edit):
            plan = quiet_plan()
            edit(plan)
            return self.d.refusal(plan)
        work = lambda plan: plan['roles'][0]['argv']  # noqa: E731
        management = lambda plan: plan['roles'][1]['argv']  # noqa: E731
        cases = {
            'management flag': lambda p: management(p).insert(-1, '--remote-control'),
            'management flag with a name': lambda p: management(p).insert(-1, '--remote-control=e2e'),
            'work flag': lambda p: work(p).insert(-1, '--remote-control'),
            'management push': lambda p: p['management_settings'].update(agentPushNotifEnabled=True),
            'management remote at startup unset': lambda p: p['management_settings'].pop('remoteControlAtStartup'),
            'work push unset': lambda p: work(p).__setitem__(4, json.dumps({'crossSessionInbound': 'accept',
                                                                           'remoteControlAtStartup': False})),
            'work without settings': lambda p: work(p).__delitem__(slice(3, 5)),
            'no management settings shown': lambda p: p.pop('management_settings'),
            'work keeps the connectors': lambda p: p['roles'][0]['env']['set'].pop('ENABLE_CLAUDEAI_MCP_SERVERS'),
            'management keeps the connectors': lambda p: p['roles'][1]['env']['set'].update(
                ENABLE_CLAUDEAI_MCP_SERVERS='true'),
            'no environment shown': lambda p: p['roles'][0].pop('env'),
            'work flag settings keep the connectors': lambda p: work(p).__setitem__(4, json.dumps(
                {'crossSessionInbound': 'accept', 'remoteControlAtStartup': False, 'agentPushNotifEnabled': False})),
            'management flag settings keep the connectors': lambda p: p['management_settings'].pop(
                'disableClaudeAiConnectors'),
            'no session': lambda p: p.__setitem__('roles', []),
        }
        for what, edit in cases.items():
            with self.subTest(what):
                self.assertTrue(changed(edit), what)
        self.assertTrue(self.d.refusal(quiet_plan(), {'remoteControlAtStartup': True}))
        self.assertTrue(self.d.refusal(quiet_plan(), {'agentPushNotifEnabled': True}))

    def test_the_runs_own_settings_pass_the_launchers_dry_run(self):
        # The launcher itself, in dry-run mode, with the settings the run writes: nothing is started.
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'HOME': tmp}):
            run = self.d.Run(Path(tmp) / 'e2e', keep=False)
            run.setup()
            with patch.object(self.d, 'managed_settings', return_value=None):
                self.d.guard(run)
            text = (run.dir / 'run.log').read_text()
            self.assertIn('no session carries Remote Control, push or connectors', text)
            for key in ('pm_remote_control', 'pm_push', 'pm_connectors'):
                with self.assertRaises(ValueError):
                    run.set_setting(key, 'on')
            # The same settings turned on are refused before any launch.
            path = run.settings_path()
            path.write_text(path.read_text().replace('pm_push: off', 'pm_push: on'))
            with patch.object(self.d, 'managed_settings', return_value=None), self.assertRaises(SystemExit) as raised:
                self.d.guard(run)
            self.assertEqual(raised.exception.code, 2)
            self.assertIn('REFUSED: work does not turn push off', (run.dir / 'run.log').read_text())
            path.write_text(path.read_text().replace('pm_push: on', 'pm_push: off').replace(
                'pm_connectors: off', 'pm_connectors: work-off'))
            with patch.object(self.d, 'managed_settings', return_value=None), self.assertRaises(SystemExit):
                self.d.guard(run)
            self.assertIn('REFUSED: management would start with the account\'s connectors',
                          (run.dir / 'run.log').read_text())


OFFER = textwrap.dedent("""\
     Make auto mode your default permission mode?

     Auto mode lets Claude handle permission prompts automatically.

     > Yes, set auto mode as my default permission mode
       No, keep bypass permissions

     Enter to confirm · Esc to close
""")


class AutoModeOffer(unittest.TestCase):
    """The offer to make auto mode the user's default: the launcher's flag settings must keep it away,
    and the run never answers it or types into it."""

    def setUp(self):
        self.d = driver()

    def pinned(self, plan, mode):
        work = plan['roles'][0]['argv']
        flags = json.loads(work[4])
        flags['permissions'] = {'defaultMode': mode}
        work[4] = json.dumps(flags)
        plan['management_settings']['permissions'] = {'allow': [], 'defaultMode': 'default'}
        return plan

    def test_a_plan_without_the_mode_is_refused_when_the_user_names_a_default(self):
        self.assertEqual(self.d.refusal(quiet_plan()), [])
        reasons = self.d.refusal(quiet_plan(), user_mode='bypassPermissions')
        self.assertEqual(len(reasons), 2, reasons)
        self.assertTrue(all('auto mode' in r for r in reasons), reasons)
        self.assertEqual(self.d.refusal(self.pinned(quiet_plan(), 'bypassPermissions'), user_mode='bypassPermissions'), [])

    def test_the_user_mode_is_read_from_the_home_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(self.d.user_mode(tmp))
            (Path(tmp) / '.claude').mkdir()
            (Path(tmp) / '.claude/settings.json').write_text(json.dumps({'permissions': {'defaultMode': 'acceptEdits'}}))
            self.assertEqual(self.d.user_mode(tmp), 'acceptEdits')

    def test_the_runs_own_settings_pass_the_dry_run_over_a_bypass_default(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'HOME': tmp}):
            (Path(tmp) / '.claude').mkdir()
            (Path(tmp) / '.claude/settings.json').write_text(json.dumps(
                {'permissions': {'defaultMode': 'bypassPermissions'}, 'skipDangerousModePermissionPrompt': True}))
            run = self.d.Run(Path(tmp) / 'e2e', keep=False)
            run.setup()
            with patch.object(self.d, 'managed_settings', return_value=None):
                self.d.guard(run)
            self.assertIn('no session carries Remote Control, push or connectors', (run.dir / 'run.log').read_text())

    def test_the_offer_is_never_answered_and_stops_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self.d.Run(Path(tmp) / 'e2e', keep=False)
            with patch.object(run, 'keys') as keys, self.assertRaises(SystemExit) as raised:
                run.answer_dialog('management', 7, OFFER)
            keys.assert_not_called()
            self.assertEqual(raised.exception.code, 3)
            self.assertIn('auto mode', ' '.join(run.log_lines))
            self.assertIn('No, keep', ' '.join(run.log_lines))

    def test_a_reworded_numbered_offer_is_never_answered(self):
        # A later wording drawn as a numbered list must not reach the numbered-yes answer.
        reworded = ('Use auto mode by default from now on?\n\n  \u276f 1. Yes, use auto mode by default\n'
                    '    2. No\n\n  Enter to confirm\n')
        with tempfile.TemporaryDirectory() as tmp:
            run = self.d.Run(Path(tmp) / 'e2e', keep=False)
            with patch.object(run, 'keys') as keys, self.assertRaises(SystemExit) as raised:
                run.answer_dialog('work', 7, reworded)
            keys.assert_not_called()
            self.assertEqual(raised.exception.code, 3)

    def test_a_mode_named_above_the_user_needs_none_in_the_flags(self):
        # The launcher names the user's mode only when nothing above it does, and the offer cannot show then.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / '.claude').mkdir()
            self.assertEqual(self.d.offer_mode('bypassPermissions', project, None), 'bypassPermissions')
            (project / '.claude/settings.json').write_text(json.dumps({'permissions': {'defaultMode': 'default'}}))
            self.assertIsNone(self.d.offer_mode('bypassPermissions', project, None))
            (project / '.claude/settings.json').unlink()
            self.assertIsNone(self.d.offer_mode('bypassPermissions', project, {'permissions': {'defaultMode': 'plan'}}))

    def test_a_project_mode_passes_the_dry_run_over_a_bypass_default(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'HOME': tmp}):
            (Path(tmp) / '.claude').mkdir()
            (Path(tmp) / '.claude/settings.json').write_text(json.dumps(
                {'permissions': {'defaultMode': 'bypassPermissions'}, 'skipDangerousModePermissionPrompt': True}))
            run = self.d.Run(Path(tmp) / 'e2e', keep=False)
            run.setup()
            (run.project / '.claude/settings.json').write_text(json.dumps({'permissions': {'defaultMode': 'default'}}))
            with patch.object(self.d, 'managed_settings', return_value=None):
                self.d.guard(run)
            self.assertIn('no session carries Remote Control, push or connectors', (run.dir / 'run.log').read_text())

    def test_a_named_session_at_rest_reads_idle(self):
        # Claude Code draws a session's -n name in the input box's top rule.
        idle = ('✻ Baked for 28s · done 5:14 PM\n' + '─' * 20 + ' e2e-abcdef-board ─\n❯ \n' + '─' * 40 +
                '\n  ⎇ main  Model  Weekly\n  ⏸ manual mode on\n')
        with tempfile.TemporaryDirectory() as tmp:
            run = self.d.Run(Path(tmp) / 'e2e', keep=False)
            with patch.object(run, 'pane_of', return_value=7), patch.object(run, 'dump', return_value=idle), \
                    patch.object(run, 'transcript', return_value=None), \
                    patch.object(run, 'record', return_value={'name': 'e2e-abcdef-board'}):
                self.assertTrue(run.wait_idle('management', timeout=5))

    def test_nothing_is_typed_into_a_dialog(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = self.d.Run(Path(tmp) / 'e2e', keep=False)
            with patch.object(run, 'pane_of', return_value=7), patch.object(run, 'wait_idle', return_value=False), \
                    patch.object(run, 'dump', return_value=OFFER), patch.object(run, 'z') as z, \
                    patch.object(run, 'keys') as keys, self.assertRaises(RuntimeError):
                run.type('work', 'Check: reply ok.')
            z.assert_not_called()
            keys.assert_not_called()


class ScratchSettings(unittest.TestCase):
    def test_both_projects_carry_remote_control_push_connectors_and_tools_off_in_local_settings(self):
        d = driver()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'HOME': tmp}):
            run = d.Run(Path(tmp) / 'e2e', keep=False)
            run.setup()
            local = json.loads((run.project / '.claude/settings.local.json').read_text())
            self.assertEqual(local, {'remoteControlAtStartup': False, 'agentPushNotifEnabled': False,
                                     'disableClaudeAiConnectors': True,
                                     'permissions': {'deny': ['PushNotification', 'RemoteTrigger']}})
        text = (ROOT / 'tests/e2e/two_sessions.py').read_text()
        self.assertGreaterEqual(text.count('write_quiet_local('), 3)  # defined once, used by both projects


class Cleaning(unittest.TestCase):
    """A failed check, a TERM and an earlier run's leftovers all end with nothing of the run left."""

    def setUp(self):
        self.d = driver()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.base = self.tmp / 'e2e'
        self.home = self.tmp / 'home'
        (self.home / '.claude/projects').mkdir(parents=True)
        bin_dir = self.tmp / 'bin'
        bin_dir.mkdir()
        (bin_dir / 'zellij').write_text('#!' + sys.executable + '\n' + FAKE_ZELLIJ)
        (bin_dir / 'zellij').chmod(0o755)
        self.zstate = self.tmp / 'zellij.json'
        self.zlog = self.tmp / 'zellij.log'
        self.zstate.write_text(json.dumps(['claude']))
        self.zlog.touch()
        self.env = {'PATH': '%s:%s' % (bin_dir, os.environ['PATH']), 'HOME': str(self.home),
                    'FAKE_ZELLIJ_STATE': str(self.zstate), 'FAKE_ZELLIJ_LOG': str(self.zlog),
                    'SQUAD_E2E_DIR': str(self.base)}
        p = patch.dict(os.environ, self.env)
        p.start()
        self.addCleanup(p.stop)
        self.procs = []
        self.addCleanup(self.reap)

    def reap(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def stand_in(self, name):
        """A sleeping process whose command line carries `-n NAME`, as a Claude Code session's does."""
        proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)', '-n', name])
        self.procs.append(proc)
        return proc

    def plant(self, folder, hexid, decoy=None):
        """A run's leftovers: its zellij session, two live sessions with records and transcripts."""
        state = folder / 'state/runtime/pm'
        state.mkdir(parents=True)
        procs = []
        for role, suffix in (('work', 'work'), ('management', 'board')):
            proc = self.stand_in('e2e-%s-%s' % (hexid, suffix))
            procs.append(proc)
            sid = '%s-%s' % (hexid, role)
            (state / (role + '.json')).write_text(json.dumps({'pid': proc.pid, 'session_id': sid}))
            transcript = self.home / '.claude/projects/-elsewhere' / (sid + '.jsonl')
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text('{}\n')
        if decoy:
            (state / 'single.json').write_text(json.dumps({'pid': decoy.pid, 'session_id': 'not-ours'}))
        key = self.home / '.claude/projects' / re.sub(r'[^A-Za-z0-9]', '-', str(
            (folder / 'e2e-project').resolve()))
        key.mkdir(parents=True)
        (key / 'x.jsonl').write_text('{}\n')
        listed = json.loads(self.zstate.read_text())
        self.zstate.write_text(json.dumps(listed + ['e2e-squad-' + hexid]))
        return procs

    def assert_nothing_left(self, hexid, procs):
        for proc in procs:
            self.assertIsNotNone(proc.wait(timeout=10), 'a stand-in session still runs')
        self.assertFalse((self.base / ('run-' + hexid)).exists())
        self.assertEqual(list(self.home.glob('.claude/projects/*/%s-*.jsonl' % hexid)), [])
        self.assertEqual([p.name for p in (self.home / '.claude/projects').iterdir() if 'run-' + hexid in p.name], [])
        self.assertEqual(json.loads(self.zstate.read_text()), ['claude'])
        calls = [json.loads(line) for line in self.zlog.read_text().splitlines()]
        self.assertIn(['kill-session', 'e2e-squad-' + hexid], calls)
        self.assertFalse([c for c in calls if 'claude' in c], 'the session named claude was touched')

    def fake_start(self, sessions):
        def check_start(run):
            sessions.extend(self.plant(run.dir, run.hex))
            run.result('1', 'passed', 'stand-ins started')
            return True
        return check_start

    def test_a_failing_check_leaves_nothing_behind(self):
        sessions = []

        def check_question(run):
            raise AssertionError('the question was not answered')
        start = self.fake_start(sessions)
        steps = ((start, ('1',)), (check_question, ('3',)))
        with patch.object(self.d, 'BASE', str(self.base)), patch.object(self.d, 'check_start', start), \
                patch.object(self.d, 'STEPS', steps), patch.object(self.d, 'guard'):
            code = self.d.main(['--only', '3'])
        self.assertEqual(code, 1)
        [folder_hex] = {c[-1][len('e2e-squad-'):] for c in map(json.loads, self.zlog.read_text().splitlines())
                        if c[0] == 'kill-session'}
        self.assert_nothing_left(folder_hex, sessions)

    def test_a_stop_on_the_offer_still_prints_the_results(self):
        sessions = []

        def check_relay(run):
            raise SystemExit(3)
        start = self.fake_start(sessions)
        steps = ((start, ('1',)), (check_relay, ('2',)))
        out = io.StringIO()
        with patch.object(self.d, 'BASE', str(self.base)), patch.object(self.d, 'check_start', start), \
                patch.object(self.d, 'STEPS', steps), patch.object(self.d, 'guard'), redirect_stdout(out):
            code = self.d.main(['--only', '2'])
        self.assertEqual(code, 3)
        printed = json.loads(out.getvalue()[out.getvalue().index('{'):])
        self.assertEqual(printed['results']['1']['status'], 'passed')
        self.assertEqual(printed['results']['2']['status'], 'not reached')

    def test_a_term_leaves_nothing_behind(self):
        # The driver runs as its own process; its first check starts the stand-ins and then hangs.
        ready = self.tmp / 'ready.json'
        script = self.tmp / 'hang.py'
        script.write_text(textwrap.dedent('''
            import json, subprocess, sys, time
            from pathlib import Path
            from unittest.mock import patch
            sys.path.insert(0, %r)
            import two_sessions as d

            def check_start(run):
                state = run.dir / 'state/runtime/pm'
                state.mkdir(parents=True)
                pids = []
                for role, suffix in (('work', 'work'), ('management', 'board')):
                    proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)', '-n',
                                             'e2e-%%s-%%s' %% (run.hex, suffix)])
                    pids.append(proc.pid)
                    (state / (role + '.json')).write_text(json.dumps({'pid': proc.pid, 'session_id': run.hex + role}))
                listed = json.load(open(%r))
                json.dump(listed + [run.session], open(%r, 'w'))
                Path(%r).write_text(json.dumps({'hex': run.hex, 'pids': pids}))
                time.sleep(120)
                return True

            with patch.object(d, 'check_start', check_start), patch.object(d, 'guard'), \\
                    patch.object(d, 'STEPS', ((check_start, ('1',)),)):
                sys.exit(d.main(['--only', '1']))
        ''' % (str(Path(self.d.__file__).parent), str(self.zstate), str(self.zstate), str(ready))))
        proc = subprocess.Popen([sys.executable, '-B', str(script)], env=dict(os.environ), stdout=subprocess.DEVNULL)
        self.procs.append(proc)
        deadline = time.time() + 30
        while not ready.exists() and time.time() < deadline:
            time.sleep(0.1)
        seen = json.loads(ready.read_text())
        self.assertTrue((self.base / ('run-' + seen['hex'])).exists())
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=30), 128 + signal.SIGTERM)
        for pid in seen['pids']:
            deadline = time.time() + 10
            while not self.d.gone(pid) and time.time() < deadline:
                time.sleep(0.1)
            self.assertTrue(self.d.gone(pid), 'stand-in %d still runs' % pid)
        self.assert_nothing_left(seen['hex'], [])

    def test_the_next_run_cleans_an_earlier_leftover_and_nothing_else(self):
        decoy = self.stand_in('someone-else-board')
        lookalike = self.stand_in('e2e-not-a-run-work')
        # A run elsewhere (another SQUAD_E2E_DIR): its name has the shape, but no folder here names it.
        elsewhere = self.stand_in('e2e-ffffff-work')
        procs = self.plant(self.base / 'run-a1b2c3', 'a1b2c3', decoy=decoy)
        self.zstate.write_text(json.dumps(json.loads(self.zstate.read_text()) + ['squad-e2e-a1b2c3', 'e2e-work']))
        done = self.d.sweep(self.base)
        self.assertIn('zellij session e2e-squad-a1b2c3', done)
        self.assertIsNone(decoy.poll(), 'a recorded process without the run\'s name was killed')
        self.assertIsNone(lookalike.poll())
        self.assertIsNone(elsewhere.poll())
        self.zstate.write_text(json.dumps([n for n in json.loads(self.zstate.read_text())
                                           if n not in ('squad-e2e-a1b2c3', 'e2e-work')]))
        self.assert_nothing_left('a1b2c3', procs)

    def test_keep_keeps_the_files_but_never_the_sessions(self):
        procs = self.plant(self.base / 'run-d4e5f6', 'd4e5f6')
        (self.base / 'run-d4e5f6/KEEP').touch()
        self.d.sweep(self.base)
        for proc in procs:
            self.assertIsNotNone(proc.wait(timeout=10))
        self.assertTrue((self.base / 'run-d4e5f6/state').exists())
        self.assertNotIn('e2e-squad-d4e5f6', json.loads(self.zstate.read_text()))

    def test_the_shell_entry_sweeps_on_exit_even_when_the_driver_fails(self):
        # The shell entry's own checks pass with stand-ins; the driver then exits on a bad argument
        # before its own sweep, so only the trap can have cleaned the leftover.
        bin_dir = Path(self.env['PATH'].split(':')[0])
        (bin_dir / 'claude').write_text('#!/bin/sh\nexit 0\n')
        (bin_dir / 'claude').chmod(0o755)
        procs = self.plant(self.base / 'run-0a0b0c', '0a0b0c')
        out = subprocess.run(['bash', str(ROOT / 'tests/e2e/two-sessions.sh'), '--only', '9'], capture_output=True,
                             text=True, timeout=60, env=dict(os.environ))
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assert_nothing_left('0a0b0c', procs)

    def test_a_run_of_another_folder_is_left_alone_even_when_its_session_is_listed(self):
        # Another live run under a different test folder: its zellij session is listed and its
        # process runs, but this folder holds no run folder for it.
        other = self.stand_in('e2e-ffffff-work')
        self.zstate.write_text(json.dumps(json.loads(self.zstate.read_text()) + ['e2e-squad-ffffff']))
        done = self.d.sweep(self.base)
        self.assertEqual(done, [])
        self.assertIsNone(other.poll(), 'the other folder\'s live session was killed')
        self.assertIn('e2e-squad-ffffff', json.loads(self.zstate.read_text()))
        calls = [json.loads(line) for line in self.zlog.read_text().splitlines()]
        self.assertFalse([c for c in calls if c[0] in ('kill-session', 'delete-session')])

    def test_kill_checks_the_command_line_again_before_the_hard_kill(self):
        # A process that ignores TERM, whose pid is then "reused" by something else: no KILL goes out.
        sent = []
        lines = iter([['unrelated']])  # read again just before the KILL
        with patch.object(self.d.os, 'kill', side_effect=lambda pid, sig: sent.append(sig)), \
                patch.object(self.d, 'gone', return_value=False), patch.object(self.d.time, 'time',
                                                                              side_effect=[0, 99, 100, 199]), \
                patch.object(self.d.time, 'sleep'), \
                patch.object(self.d, 'command_line', side_effect=lambda pid: next(lines)):
            self.d.kill(4242, self.base, {'abcdef'})
        self.assertEqual(sent, [signal.SIGTERM])

    def test_a_second_run_is_refused_and_cleans_nothing(self):
        procs = self.plant(self.base / 'run-112233', '112233')
        with self.d.exclusive(self.base), self.assertRaises(SystemExit) as raised:
            with patch.object(self.d, 'BASE', str(self.base)):
                self.d.main(['--sweep'])
        self.assertEqual(raised.exception.code, 2)
        self.assertTrue(all(p.poll() is None for p in procs))
        self.assertTrue((self.base / 'run-112233').exists())


if __name__ == '__main__':
    unittest.main()
