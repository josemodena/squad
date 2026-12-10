"""Exercise CLI selection and installer boundaries without real harness/GitHub calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_conductor import SHORT  # noqa: E402
from test_pm_sessions import DEAD_PID, FAKE_CLAUDE, FAKE_ZELLIJ, own_start  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

class CLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / 'project with spaces'
        self.project.mkdir()
        self.env = {k:v for k,v in os.environ.items() if not k.startswith(('SQUAD_', 'CLAUDE_', 'CODEX_'))}
        self.env['HOME'] = self.tmp.name
    def config(self, harness):
        path = self.project / ('.codex' if harness == 'codex' else '.claude')
        path.mkdir(exist_ok=True)
        (path/'squad.local.md').write_text('---\nrepository: example/demo\nscratch_root: '+self.tmp.name+'/state\n---\n')
    def run_cli(self, *args):
        return subprocess.run([str(ROOT/'bin/squad'), *args], cwd=self.project, env=self.env, capture_output=True, text=True)
    def test_help_needs_no_project_or_auth(self):
        result = self.run_cli('--help')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('doctor', result.stdout)
    def test_infers_both_role_maps(self):
        for harness, model in [('codex','gpt-6-astra'),('claude-code','fable')]:
            with self.subTest(harness=harness):
                self.config(harness)
                result = self.run_cli('--harness', harness, 'models')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['project-manager'], model)
    def test_upgrade_check_is_read_only_and_preserves_project_override(self):
        self.config('codex')
        config = self.project/'.codex/squad.local.md'
        config.write_text(config.read_text().replace('repository:', 'engineer_model: legacy-model\nrepository:'))
        original = config.read_bytes()
        fake = Path(self.tmp.name)/'fake'; fake.mkdir()
        codex = fake/'codex'
        codex.write_text('#!/usr/bin/env python3\nimport json,sys\nassert sys.argv[1:]==["debug","models"]\nprint(json.dumps({"models":[{"slug":"legacy-model","upgrade":{"model":"new-model"}},{"slug":"new-model"}]}))\n')
        codex.chmod(0o755)
        self.env['PATH'] = str(fake)+os.pathsep+self.env['PATH']
        result = self.run_cli('models', '--check-upgrades')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['roles']['engineer']['suggested_model'], 'new-model')
        self.assertEqual(config.read_bytes(), original)
        self.assertFalse((Path(self.tmp.name)/'state').exists())

    def test_claude_upgrade_check_explains_alias_limit(self):
        self.config('claude-code')
        result = self.run_cli('models', '--check-upgrades')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'unsupported')

    def test_auto_detect_and_reject_ambiguity(self):
        self.config('codex')
        self.assertEqual(self.run_cli('models').returncode, 0)
        self.config('claude-code')
        result = self.run_cli('models')
        self.assertEqual(result.returncode, 2)
        self.assertIn('both', result.stderr)
    def test_pause_reason_preserves_shell_characters(self):
        self.config('codex')
        reason = 'literal $(touch SHOULD_NOT_EXIST); `echo x`'
        result = self.run_cli('pause', '--reason', reason)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.project/'SHOULD_NOT_EXIST').exists())
        self.assertIn(reason, self.run_cli('state').stdout)
        self.assertTrue(json.loads(self.run_cli('status').stdout)['paused'])
    def test_explicit_project_from_elsewhere(self):
        self.config('claude-code')
        result = subprocess.run([str(ROOT/'bin/squad'), '--project', str(self.project), 'models'], cwd=self.tmp.name, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
    def test_claude_session_refused(self):
        result = self.run_cli('--harness','claude-code','session','attach')
        self.assertEqual(result.returncode, 2)
        self.assertIn('only for Codex', result.stderr)
    def test_doctor_checks_gh_version_offline(self):
        fake = Path(self.tmp.name)/'fake'; fake.mkdir()
        self.env['PATH'] = str(fake)+os.pathsep+self.env['PATH']
        for version, expected in [('2.45.0', 'FAIL'), ('2.46.0', 'OK'), ('2.101.0', 'OK'), ('unknown', 'FAIL')]:
            tool = fake/'gh'
            tool.write_text('#!/bin/sh\nprintf "gh version '+version+'\\n"\n')
            tool.chmod(0o755)
            result = self.run_cli('--harness', 'codex', 'doctor', '--offline')
            line = next(line for line in result.stdout.splitlines() if 'GitHub CLI >=' in line)
            self.assertTrue(line.startswith(expected), line)
            if expected == 'FAIL':
                self.assertNotEqual(result.returncode, 0)
    def test_cli_install_idempotent_and_no_overwrite(self):
        target = Path(self.tmp.name)/'bin with spaces'
        def install():
            return subprocess.run(['bash',str(ROOT/'install.sh'),'codex','--cli-only','--bin-dir',str(target)],env=self.env,capture_output=True,text=True)
        for _ in range(2):
            result = install(); self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual((target/'squad').resolve(), ROOT/'bin/squad')
        (target/'squad').unlink(); (target/'squad').write_text('keep me')
        self.assertNotEqual(install().returncode,0)
        self.assertEqual((target/'squad').read_text(),'keep me')
    def test_installer_uses_local_marketplace_without_starting_agents(self):
        fake = Path(self.tmp.name)/'fake'; fake.mkdir()
        log = Path(self.tmp.name)/'calls'
        for tool in ['codex','claude']:
            path=fake/tool
            path.write_text('#!/usr/bin/env python3\nimport json,os,sys\nwith open(os.environ["CALL_LOG"],"a") as f: f.write(json.dumps(sys.argv[1:])+"\\n")\n')
            path.chmod(0o755)
        self.env.update(PATH=str(fake)+os.pathsep+self.env['PATH'],CALL_LOG=str(log))
        for harness in ['codex','claude-code']:
            result=subprocess.run(['bash',str(ROOT/'install.sh'),harness,'--bin-dir',str(Path(self.tmp.name)/'bin')],env=self.env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
        calls=[json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(calls, [['plugin','marketplace','add',str(ROOT)],['plugin','add','squad@squad'],['plugin','marketplace','add',str(ROOT)],['plugin','install','squad@squad','--scope','user']])

class TheProjectManagerSessions(unittest.TestCase):
    """squad stop, the hold squad start releases, the status lines and the doctor's checks (Claude Code)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = self.base = Path(self.tmp.name)
        self.project = base / 'project'
        (self.project / '.claude').mkdir(parents=True)
        (base / 'home').mkdir()
        self.bin = base / 'bin'
        self.bin.mkdir()
        self.claude_version = '2.1.336 (Claude Code)'
        self.stop_wait = '0'
        for name, body in (('zellij', SHORT + FAKE_ZELLIJ), ('claude', FAKE_CLAUDE)):
            (self.bin / name).write_text('#!' + sys.executable + '\n' + body)
            (self.bin / name).chmod(0o755)
        self.scratch = base / 'scratch'
        self.pm = self.scratch / 'runtime/pm'
        self.pm.mkdir(parents=True)
        self.log = base / 'fake.log'
        self.log.touch()
        self.settings('two')
        self.zellij([{'id': 0, 'name': 'Tab #1', 'pane': 0}, {'id': 5, 'name': 'lead', 'pane': 105},
                     {'id': 6, 'name': 'board', 'pane': 106}])

    def settings(self, mode, extra=''):
        (self.project / '.claude/squad.local.md').write_text(
            '---\nrepository: example/demo\nscratch_root: %s\nconductor_tab: lead\nconductor_session: claude\n'
            'pm_sessions: %s\nproject_manager_model: opus\n%s---\n' % (self.scratch, mode, extra))

    def zellij(self, tabs):
        (self.base / 'zellij.json').write_text(json.dumps({'sessions': {'claude': {'tabs': tabs, 'clients': []}},
                                                           'next': 20}))

    def tabs(self):
        return [t['name'] for t in json.loads((self.base / 'zellij.json').read_text())['sessions']['claude']['tabs']]

    def role(self, role, live, tab_id, **values):
        sid = {'work': 'w-1', 'management': 'm-1', 'single': 's-1'}[role]
        record = {'schema': 1, 'role': role, 'launch_id': 'old', 'session_id': sid, 'name': 'demo-' + role,
                  'tab': 'board' if role == 'management' else 'lead', 'tab_id': tab_id, 'zellij_session': 'claude',
                  'project': str(self.project), 'status': 'running', 'started_at': 1.0, 'hook_seen_at': 2.0,
                  'pid': os.getpid() if live else DEAD_PID, 'pid_started': own_start() if live else '1',
                  'remote_control': role == 'management', 'push': role == 'management'}
        record.update(values)
        (self.pm / (role + '.json')).write_text(json.dumps(record))

    def activity(self, sid, pane, **values):
        directory = self.scratch / 'conductor-sessions'
        directory.mkdir(parents=True, exist_ok=True)
        record = {'session_id': sid, 'zellij_session': 'claude', 'zellij_pane': str(pane), 'harness_pid': os.getpid(),
                  'harness_started': own_start(), 'started_at': 100.0, 'last_prompt_at': 110.0, 'last_stop_at': 120.0}
        record.update(values)
        (directory / (sid + '.json')).write_text(json.dumps(record))

    def squad(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('SQUAD_', 'CLAUDE', 'ZELLIJ'))}
        env.update(PATH=str(self.bin) + os.pathsep + env['PATH'], HOME=str(self.base / 'home'),
                   FAKE_LOG=str(self.log), FAKE_ZELLIJ_STATE=str(self.base / 'zellij.json'),
                   FAKE_CLAUDE_VERSION=self.claude_version, SQUAD_PM_STOP_WAIT=self.stop_wait)
        return subprocess.run([str(ROOT / 'bin/squad'), '--harness', 'claude-code', *args], cwd=self.project,
                              env=env, capture_output=True, text=True, timeout=120)

    def hold(self):
        path = self.scratch / 'conductor.hold'
        return json.loads(path.read_text()) if path.exists() else None

    def doctor_lines(self, needle):
        result = self.squad('doctor', '--offline')
        return [line for line in result.stdout.splitlines() if needle in line], result

    def test_stop_refuses_while_agent_pending(self):
        self.role('work', True, 5)
        self.role('management', True, 6)
        self.activity('w-1', 105, pending_background=1)
        result = self.squad('stop')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('1 background task(s)', result.stdout)
        self.assertEqual(self.tabs(), ['Tab #1', 'lead', 'board'])
        self.assertEqual(self.hold()['set_by'], 'squad-stop')
        result = self.squad('stop', '--force')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.tabs(), ['Tab #1'])

    def test_stop_sets_hold_start_releases_it(self):
        self.role('work', True, 5)
        self.role('management', True, 6)
        self.activity('w-1', 105, pending_background=0, pending_crons=0)
        result = self.squad('stop')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.tabs(), ['Tab #1'])
        self.assertEqual(self.hold()['set_by'], 'squad-stop')
        for role in ('work', 'management'):
            record = json.loads((self.pm / (role + '.json')).read_text())
            record.update(pid=DEAD_PID, pid_started='1')   # the closed tab ended its process
            (self.pm / (role + '.json')).write_text(json.dumps(record))
        result = self.squad('start', '--background')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Released the conductor hold that squad stop set.', result.stdout)
        self.assertIsNone(self.hold())
        self.assertEqual(sorted(self.tabs()), ['Tab #1', 'board', 'lead'])

    def test_stop_waits_for_the_closed_conversations_to_end(self):
        # Seen with real zellij: a closed tab's Claude Code takes a moment to exit, and a
        # squad status run straight after squad stop still said "live".
        def orphan(seconds):
            out = subprocess.run(['bash', '-c', 'sleep %s >/dev/null 2>&1 & echo $!' % seconds],
                                 capture_output=True, text=True)
            pid = int(out.stdout)
            return pid, Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[19]
        pid, started = orphan(1)
        self.role('work', True, 5, pid=pid, pid_started=started)
        stays, stays_started = orphan(30)
        self.addCleanup(lambda: subprocess.run(['kill', str(stays)]))
        self.role('management', True, 6, pid=stays, pid_started=stays_started)
        self.activity('w-1', 105, pending_background=0, pending_crons=0)
        self.stop_wait = '3'
        result = self.squad('stop')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Still ending after 3 seconds: management', result.stdout)
        self.assertNotIn('work', result.stdout.split('Still ending', 1)[1])
        lines = self.squad('status').stderr
        self.assertIn('work: tab lead, name demo-work, dead', lines)

    def test_stop_with_a_wait_that_is_not_a_number_uses_the_default(self):
        # The tabs are closed before the wait is read: a bad setting must not crash after that.
        pid = subprocess.run(['bash', '-c', 'sleep 0.5 >/dev/null 2>&1 & echo $!'], capture_output=True, text=True)
        pid = int(pid.stdout)
        started = Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[19]
        self.role('work', True, 5, pid=pid, pid_started=started)
        self.activity('w-1', 105, pending_background=0, pending_crons=0)
        for value in ('soon', '-3', 'nan', 'inf'):
            with self.subTest(value=value):
                self.stop_wait = value
                result = self.squad('stop')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertIn('stay resumable', result.stdout)

    def test_start_prints_foreign_hold(self):
        self.zellij([{'id': 0, 'name': 'Tab #1', 'pane': 0}])
        self.assertEqual(self.squad('hold', 'the decider is away').returncode, 0)
        result = self.squad('start', '--background')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('The conductor hold is still in force: the decider is away', result.stdout)
        self.assertEqual(self.hold()['reason'], 'the decider is away')

    def test_status_shows_both_roles(self):
        self.role('work', True, 5)
        self.role('management', False, 6)
        self.activity('w-1', 105)
        result = self.squad('status')
        lines = result.stderr.splitlines()
        work = next(line for line in lines if line.startswith('work:'))
        management = next(line for line in lines if line.startswith('management:'))
        for text in ('tab lead', 'name demo-work', 'live', 'idle', 'last turn 1970-01-01 00:02 UTC',
                     'relay nothing unacked', 'Remote Control off', 'push off'):
            self.assertIn(text, work)
        for text in ('tab board', 'dead', 'Remote Control on', 'push on'):
            self.assertIn(text, management)

    def test_status_shows_remote_control_and_push_off(self):
        self.role('management', True, 6, remote_control=False, push=False)
        management = next(line for line in self.squad('status').stderr.splitlines() if line.startswith('management:'))
        self.assertIn('Remote Control off, push off', management)

    def test_doctor_shows_remote_control_and_push(self):
        [remote], _ = self.doctor_lines('Remote Control')
        [push], _ = self.doctor_lines('push notifications')
        self.assertTrue(remote.startswith('NOTE') and 'on for the management session (pm_remote_control: on)' in remote, remote)
        self.assertTrue(push.startswith('NOTE') and 'pm_push: on' in push, push)
        self.settings('two', 'pm_remote_control: off\npm_push: off\n')
        [remote], _ = self.doctor_lines('Remote Control')
        [push], _ = self.doctor_lines('push notifications')
        self.assertTrue(remote.startswith('OK') and 'off for every launched session (pm_remote_control: off)' in remote, remote)
        self.assertTrue(push.startswith('OK') and 'pm_push: off' in push, push)
        self.settings('two', 'pm_push: perhaps\n')
        [push], result = self.doctor_lines('pm_push')
        self.assertTrue(push.startswith('FAIL') and 'on or off, not perhaps' in push, push)
        self.assertNotIn('Traceback', result.stderr)

    def test_status_shows_the_connectors(self):
        self.role('work', True, 5, connectors=False)
        self.role('management', True, 6)
        lines = self.squad('status').stderr.splitlines()
        self.assertIn('connectors off', next(line for line in lines if line.startswith('work:')))
        # A record from before pm_connectors started with the account's connectors.
        self.assertIn('connectors on', next(line for line in lines if line.startswith('management:')))

    def test_doctor_shows_the_connectors(self):
        [line], _ = self.doctor_lines('connectors')
        self.assertTrue(line.startswith('NOTE') and 'pm_connectors: on' in line, line)
        self.settings('two', 'pm_connectors: work-off\n')
        [line], _ = self.doctor_lines('connectors')
        self.assertTrue(line.startswith('OK') and 'the work session' in line and 'pm_connectors: work-off' in line, line)
        self.settings('two', 'pm_connectors: off\n')
        [line], _ = self.doctor_lines('connectors')
        self.assertTrue(line.startswith('OK') and 'every launched session' in line, line)
        self.settings('two', 'pm_connectors: perhaps\n')
        [line], result = self.doctor_lines('pm_connectors')
        self.assertTrue(line.startswith('FAIL') and 'not perhaps' in line, line)
        self.assertNotIn('Traceback', result.stderr)

    def test_doctor_with_one_session_says_the_users_own_startup_setting_still_applies(self):
        self.settings('one', 'pm_remote_control: on\npm_push: on\n')
        [remote], _ = self.doctor_lines('Remote Control')
        self.assertTrue(remote.startswith('NOTE'), remote)
        self.assertIn('your own Claude Code startup setting still applies to that session', remote)
        self.assertNotIn('no session is launched', remote)

    def test_status_lists_the_unacked_relay_items(self):
        self.role('work', True, 5)
        self.role('management', True, 6)
        (self.base / 'msg').write_text('a decision is needed')
        added = self.squad('relay', 'add', '--to', 'management', '--kind', 'decision', '--file', str(self.base / 'msg'))
        self.assertEqual(added.returncode, 0, added.stdout + added.stderr)
        rid = added.stdout.strip()
        lines = self.squad('status').stderr.splitlines()
        management = next(line for line in lines if line.startswith('management:'))
        work = next(line for line in lines if line.startswith('work:'))
        self.assertIn('relay unacked ' + rid, management)
        self.assertIn('relay nothing unacked', work)

    def test_doctor_flags_refuse_inbound(self):
        (self.project / '.claude/settings.json').write_text(json.dumps({'crossSessionInbound': 'refuse'}))
        [line], result = self.doctor_lines('messages between the two sessions')
        self.assertTrue(line.startswith('FAIL'), line)
        self.assertIn('.claude/settings.json', line)
        self.assertNotEqual(result.returncode, 0)

    def test_doctor_flags_old_claude(self):
        self.claude_version = '2.1.200 (Claude Code)'
        [line], result = self.doctor_lines('Claude Code >= 2.1.236')
        self.assertTrue(line.startswith('FAIL'), line)
        self.assertIn('claude update', line)
        self.assertNotEqual(result.returncode, 0)

    def test_doctor_flags_hand_started_role(self):
        self.role('work', True, 5)
        self.activity('w-1', 105)
        # A conversation in the board tab that the launcher never started, in a process that is not
        # the work session's (a child of the work session's process would be the work session's own).
        self.activity('by-hand', 106, harness_pid=os.getppid(),
                      harness_started=Path('/proc/%d/stat' % os.getppid()).read_text().rsplit(')', 1)[1].split()[19])
        [line], result = self.doctor_lines('started by hand')
        self.assertTrue(line.startswith('FAIL'), line)
        self.assertIn('tab board', line)
        self.assertIn('/exit', line)

    def test_doctor_flags_unaccepted_bypass(self):
        self.settings('two', 'work_permission_mode: bypassPermissions\n')
        [line], result = self.doctor_lines('bypass')
        self.assertTrue(line.startswith('FAIL'), line)
        self.assertIn('claude --permission-mode bypassPermissions', line)
        (self.base / 'home/.claude').mkdir()
        (self.base / 'home/.claude/settings.json').write_text(json.dumps({'skipDangerousModePermissionPrompt': True}))
        [line], _ = self.doctor_lines('bypass')
        self.assertTrue(line.startswith('OK'), line)

    def test_stop_never_closes_a_tab_from_a_dead_record(self):
        # The recorded tab id may now name another conversation's tab (zellij reuses ids).
        self.role('work', False, 5)
        self.role('management', False, 6)
        result = self.squad('stop')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.tabs(), ['Tab #1', 'lead', 'board'])
        self.assertIn('Closed: no tab was open', result.stdout)

    def test_stop_refuses_when_the_work_session_has_no_activity_record(self):
        self.role('work', True, 5)
        self.role('management', True, 6)
        result = self.squad('stop')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('the work session has no activity record', result.stdout)
        self.assertEqual(self.tabs(), ['Tab #1', 'lead', 'board'])

    def test_a_refused_stop_says_the_conductor_stays_held(self):
        self.role('work', True, 5)
        self.activity('w-1', 105, pending_background=1)
        result = self.squad('stop')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('The conductor stays held until squad start', result.stdout)

    def test_force_does_not_cut_a_turn_running_in_management(self):
        self.role('work', True, 5)
        self.role('management', True, 6)
        self.activity('w-1', 105, pending_background=1)
        at = __import__('time').time()
        self.activity('m-1', 106, last_prompt_at=at - 30, last_stop_at=at - 600, last_activity_at=at - 30)
        for args in (('stop',), ('stop', '--force')):
            with self.subTest(args=args):
                result = self.squad(*args)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('the management session: a turn is running', result.stdout)
                self.assertEqual(self.tabs(), ['Tab #1', 'lead', 'board'])
        self.activity('m-1', 106, last_prompt_at=at - 900, last_stop_at=at - 600)
        result = self.squad('stop', '--force')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.tabs(), ['Tab #1'])

    def test_doctor_flags_a_project_refuse_behind_a_local_accept(self):
        (self.project / '.claude/settings.local.json').write_text(json.dumps({'crossSessionInbound': 'accept'}))
        (self.project / '.claude/settings.json').write_text(json.dumps({'crossSessionInbound': 'refuse'}))
        [line], result = self.doctor_lines('messages between the two sessions')
        self.assertTrue(line.startswith('FAIL'), line)
        self.assertIn('.claude/settings.json', line)

    def test_stop_is_claude_code_only(self):
        result = subprocess.run([str(ROOT / 'bin/squad'), '--harness', 'codex', 'stop'], cwd=self.project,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('only for Claude Code', result.stderr)


if __name__ == '__main__':
    unittest.main()
