"""The hooks of the two Project Manager sessions (Claude Code).

SessionStart restates the role, the peer and the relay; the management
session's prompts show what waits for it; the work session's turn ends run
the clocks: resend, unanswered question, daily STATUS, quiet days and the
stale briefing. A session started by hand takes its role from its tab and
renames only its own tab. Fake `zellij` and `claude` on PATH; time comes from
SQUAD_PM_NOW and TZ.
"""
import calendar
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock

from test_pm_sessions import PLUGIN, Fixture
import pm_sessions
import relay

HOOKS = PLUGIN / 'hooks/scripts'
# Opt-in, as the other real-zellij proofs: SQUAD_TEST_ZELLIJ=1 with zellij on PATH.
REAL_ZELLIJ = shutil.which('zellij') if os.environ.get('SQUAD_TEST_ZELLIJ') == '1' else None


def at(day, hour, minute=0):
    """Epoch of 2026-12-<day> HH:MM UTC (4 December 2026 is a Friday)."""
    return calendar.timegm((2026, 12, day, hour, minute, 0))


FRI_12, FRI_18, SAT_18, MON_09 = at(4, 12), at(4, 18), at(5, 18), at(7, 9)


class Hooks(Fixture):
    def setUp(self):
        super().setUp()
        (self.bin / 'gh').write_text('#!/bin/sh\nexit 1\n')
        (self.bin / 'gh').chmod(0o755)
        self.start()

    def ids(self, role):
        record = self.record(role)
        return record['launch_id'], record['session_id']

    def env(self, role=None, launch=None, now=FRI_12, **extra):
        env = dict(os.environ)
        env.update(SQUAD_SETTINGS=str(self.settings_file), CLAUDE_PLUGIN_ROOT=str(PLUGIN), TZ='UTC',
                   SQUAD_PM_NOW=str(now), PYTHONDONTWRITEBYTECODE='1')
        if role:
            env.update(SQUAD_PM_ROLE=role, SQUAD_PM_LAUNCH=launch or self.ids(role)[0])
        env.update(extra)
        return env

    def run_script(self, argv, payload, env):
        out = subprocess.run(argv, input=json.dumps(payload), text=True, capture_output=True, env=env,
                             cwd=str(self.project), timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def stop(self, now, sid=None, active=False, role='work', launch=None):
        sid = sid or self.ids(role)[1]
        out = self.run_script(['bash', str(HOOKS / 'pm-hook.sh'), 'stop'],
                              {'session_id': sid, 'stop_hook_active': active, 'hook_event_name': 'Stop'},
                              self.env(role, launch, now))
        return json.loads(out)['reason'] if out.strip() else ''

    def prompt(self, now, role='management', sid=None, launch=None):
        sid = sid or self.ids(role)[1]
        out = self.run_script(['bash', str(HOOKS / 'pm-hook.sh'), 'prompt'],
                              {'session_id': sid, 'prompt': 'how is it going?'}, self.env(role, launch, now))
        return json.loads(out)['hookSpecificOutput']['additionalContext'] if out.strip() else ''

    def session_hook(self, name, payload, **env):
        return self.run_script(['bash', str(HOOKS / name)], payload, self.env(**env))

    def role_hook(self, role, source='startup', sid=None, launch=None, now=FRI_12):
        sid = sid or self.ids(role)[1]
        return self.run_script([sys.executable, str(PLUGIN / 'scripts/pm_sessions.py'), '_hook'],
                               {'session_id': sid, 'source': source}, self.env(role, launch, now))

    def brief(self, when):
        (self.directory() / 'briefing.md').write_text(
            time.strftime('as of %Y-%m-%d %H:%M UTC\n', time.gmtime(when)) + 'Goal: export by Friday.\n')

    def add(self, to='management', kind='done', text='FOR DECIDER: DONE\nUsers can now export.', when=FRI_12):
        return relay.add(self.directory(), to, kind, text, now=when)

    def zellij_env(self, pane, entrypoint='cli'):
        return {'ZELLIJ': '0', 'ZELLIJ_SESSION_NAME': 'claude', 'ZELLIJ_PANE_ID': str(pane),
                'CLAUDE_CODE_ENTRYPOINT': entrypoint}

    def renames(self):
        return [c[3:] for c in self.calls() if len(c) > 3 and c[3] in ('rename-tab', 'undo-rename-tab')]


class RoleLine(Hooks):
    def test_role_line_only_when_launch_and_session_match(self):
        line = self.role_hook('management')
        self.assertIn('Squad: management session', line)
        self.assertEqual(self.role_hook('management', sid='55555555-5555-4555-8555-555555555555'), '')
        self.assertEqual(self.role_hook('management', launch='another-launch'), '')
        self.add()
        self.assertIn('r-20261204-0001', self.prompt(FRI_12))
        self.assertEqual(self.prompt(FRI_12, sid='55555555-5555-4555-8555-555555555555'), '')
        self.assertEqual(self.prompt(FRI_12, launch='another-launch'), '')
        self.brief(FRI_18)
        self.assertEqual(self.stop(FRI_18, launch='another-launch'), '')
        self.assertEqual(self.stop(FRI_18, sid='55555555-5555-4555-8555-555555555555'), '')
        self.assertIn("Send today's STATUS facts", self.stop(FRI_18))

    def test_inherited_role_variable_is_ordinary(self):
        # A claude run from the work session's Bash inherits the variables, not the session id.
        self.brief(FRI_18)
        child = '66666666-6666-4666-8666-666666666666'
        out = self.session_hook('session-start.sh', {'session_id': child, 'source': 'startup'},
                                role='work', now=FRI_18, **self.zellij_env(105, 'sdk-cli'))
        self.assertNotIn('Squad: work session', out)
        self.assertNotIn('Started by hand', out)
        self.assertEqual(self.renames(), [])
        self.assertEqual(self.stop(FRI_18, sid=child), '')
        self.add(to='work', kind='question', text='QUESTION q1\nWhen does export ship?')
        self.assertEqual(self.stop(FRI_18, sid=child), '')
        self.assertEqual(self.prompt(FRI_18, role='management', sid=child), '')
        self.assertEqual(list(self.directory().glob('status-asked-*')), [])

    def test_compact_source_prints_role_and_relay(self):
        report = self.add()
        question = self.add(to='work', kind='question', text='QUESTION q1\nWhen does export ship?', when=FRI_12 - 2400)
        line = self.role_hook('management', source='compact')
        self.assertEqual(len(line.strip().splitlines()), 1)
        self.assertIn('Squad: management session', line)
        self.assertIn(pm_names(self)['work'], line)
        self.assertIn(report, line)
        self.assertIn('q1', line)
        self.assertIn('40 minutes', line)
        line = self.role_hook('work', source='compact')
        self.assertIn('Squad: work session', line)
        self.assertIn(question, line)
        self.assertNotIn(report, line)


def pm_names(case):
    import pm_sessions
    return pm_sessions.names(case.config())


class ByHand(Hooks):
    def test_role_from_tab_when_started_by_hand(self):
        self.add_tab('Tab #3', 20)  # squad start opened lead (pane 105) and board (pane 106)
        payload = {'session_id': '77777777-7777-4777-8777-777777777777', 'source': 'startup'}
        out = self.session_hook('session-start.sh', payload, **self.zellij_env(106))
        self.assertIn('You are the management session', out)
        self.assertIn('Started by hand', out)
        self.assertIn('squad start', out)
        self.assertNotIn('{{', out)
        out = self.session_hook('session-start.sh', dict(payload, source='compact'), **self.zellij_env(105))
        self.assertIn('You are the work session', out)
        self.assertIn('Started by hand', out)
        # A headless run in that tab, and a tab of no role's name, are ordinary sessions.
        self.assertNotIn('Started by hand', self.session_hook('session-start.sh', payload,
                                                              **self.zellij_env(106, 'sdk-cli')))
        self.assertNotIn('Started by hand', self.session_hook('session-start.sh', payload, **self.zellij_env(120)))
        # With two sessions the launcher names the tabs: nothing is renamed by hand.
        self.assertEqual(self.renames(), [])
        self.write_settings(pm_sessions='one')
        self.assertNotIn('Started by hand', self.session_hook('session-start.sh', payload, **self.zellij_env(106)))

    def test_hand_started_rename_targets_own_tab_id(self):
        self.write_settings(pm_sessions='one')  # as an existing project
        self.add_tab('Tab #2', 20)
        state = self.zstate()
        state['sessions']['claude']['clients'] = [{'id': 1, 'pane': 0}]  # the Decider looks at tab 0
        self.zstate(state)
        out = self.session_hook('session-start.sh', {'session_id': 'x', 'source': 'startup'}, **self.zellij_env(120))
        self.assertIn('tab: lead', out)
        self.assertEqual(self.renames(), [['rename-tab', '--tab-id', '20', 'lead']])

    def test_undo_rename_targets_own_tab_id(self):
        self.write_settings(pm_sessions='one')
        self.add_tab('lead', 20)
        self.session_hook('session-end.sh', {'session_id': 'x'}, **self.zellij_env(120))
        self.assertEqual(self.renames(), [['undo-rename-tab', '--tab-id', '20']])
        # A pane zellij does not list is renamed back nowhere.
        self.session_hook('session-end.sh', {'session_id': 'x'}, **self.zellij_env(999))
        self.assertEqual(len(self.renames()), 1)

    def test_role_session_never_renames(self):
        launch, sid = self.ids('work')
        out = self.session_hook('session-start.sh', {'session_id': sid, 'source': 'startup'}, role='work',
                                **self.zellij_env(105))
        self.assertIn('Squad: work session', out)
        self.session_hook('session-end.sh', {'session_id': sid}, role='work', **self.zellij_env(105))
        self.write_settings(pm_sessions='one')
        self.session_hook('session-start.sh', {'session_id': sid}, role='single', launch='x', **self.zellij_env(105))
        self.assertEqual(self.renames(), [])

    @unittest.skipUnless(REAL_ZELLIJ and shutil.which('script'),
                         'set SQUAD_TEST_ZELLIJ=1 for the real-Zellij rename proof (a throwaway session)')
    def test_rename_from_unfocused_pane_real_zellij(self):
        """A client looks at tab decider-tab; a session starting in another tab renames only that tab."""
        session = 'squad-test-%d' % os.getpid()
        out = self.base / 'hook.txt'
        self.write_settings(pm_sessions='one')
        env = dict(os.environ, PATH=str(Path(REAL_ZELLIJ).parent) + ':/usr/bin:/bin', TERM='xterm-256color',
                   SHELL='/bin/bash')
        env.pop('ZELLIJ', None)

        def z(*args):
            return subprocess.run([REAL_ZELLIJ, '--session', session, 'action', *args], text=True,
                                  capture_output=True, env=env, timeout=20).stdout

        def tabs():
            return sorted({p['tab_name'] for p in json.loads(z('list-panes', '--json', '--tab') or '[]')})

        client = subprocess.Popen(['script', '-qfc', '%s attach --create %s' % (REAL_ZELLIJ, session), '/dev/null'],
                                  stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        self.addCleanup(subprocess.run, [REAL_ZELLIJ, 'delete-session', '--force', session], env=env,
                        capture_output=True, timeout=20)
        self.addCleanup(client.kill)
        for _ in range(100):
            if tabs():
                break
            time.sleep(0.2)
        z('rename-tab', 'decider-tab')
        hook = ('sleep 3; SQUAD_SETTINGS=%s CLAUDE_PLUGIN_ROOT=%s PYTHONDONTWRITEBYTECODE=1 bash %s </dev/null >%s 2>&1; '
                'sleep 60' % tuple(shlex.quote(str(x)) for x in (self.settings_file, PLUGIN, HOOKS / 'session-start.sh', out)))
        z('new-tab', '--name', 'Tab #2', '--', 'bash', '-c', hook)
        z('go-to-tab-name', 'decider-tab')  # new-tab moved the client; the Decider goes back
        for _ in range(150):
            if out.exists() and 'tab:' in out.read_text():
                break
            time.sleep(0.2)
        self.assertEqual(tabs(), ['decider-tab', 'lead'], out.read_text() if out.exists() else 'no hook output')


class WorkClock(Hooks):
    def test_status_due_blocks_once_per_day(self):
        self.brief(FRI_18)
        self.assertEqual(self.stop(FRI_18, active=True), '')
        reason = self.stop(FRI_18)
        self.assertIn("Send today's STATUS facts to the management session", reason)
        # Seen in the real run: without the mark named, the text went into the relay as "STATUS <date>".
        self.assertIn('first line FOR DECIDER: STATUS', reason)
        self.assertTrue((self.directory() / 'status-asked-2026-12-04').exists())
        self.assertEqual(self.stop(FRI_18 + 600), '')

    def test_status_not_due_after_status_sent(self):
        self.brief(FRI_18)
        self.add(kind='status', text='FOR DECIDER: STATUS\nOn track.', when=at(4, 17, 45))
        self.assertEqual(self.stop(FRI_18), '')

    def test_status_not_due_on_non_working_day(self):
        self.brief(SAT_18)
        self.assertEqual(self.stop(SAT_18), '')

    def test_no_previous_day_catch_up(self):
        relay.ack(self.directory(), self.add(when=at(4, 10)), now=at(4, 11))  # Friday's DONE; no STATUS on Friday
        self.brief(MON_09)
        self.assertEqual(self.stop(MON_09), '')

    def test_quiet_days_counts_for_decider_items(self):
        acked = self.add(when=at(1, 10))  # Tuesday
        relay.ack(self.directory(), acked, now=at(1, 11))
        self.add(to='work', kind='instruction', text='FROM DECIDER: INSTRUCTION\nGo on.', when=at(3, 10))
        work_item = relay.items(self.directory())
        relay.ack(self.directory(), [i for i in work_item if work_item[i]['to'] == 'work'][0], now=at(3, 11))
        self.brief(FRI_12)
        reason = self.stop(FRI_12)
        self.assertIn('one-line STATUS', reason)
        self.assertIn('2 working days', reason)
        self.assertEqual(self.stop(FRI_12 + 60), '')
        (self.directory() / 'quiet-asked-2026-12-04').unlink()
        relay.ack(self.directory(), self.add(when=at(3, 15)), now=at(3, 16))  # Thursday's DONE
        self.assertEqual(self.stop(FRI_12 + 120), '')

    def test_unacked_item_resent_after_30_minutes_at_most_twice(self):
        first = self.add(when=FRI_12 - 3600)
        relay.sent(self.directory(), first, 'delivered', now=FRI_12 - 3600)
        relay.ack(self.directory(), self.add(when=FRI_12 - 3600), now=FRI_12 - 3500)
        rid = self.add(when=FRI_12)
        relay.sent(self.directory(), rid, 'failed', now=FRI_12)
        self.brief(FRI_12 + 86400)
        reason = self.stop(FRI_12 + 29 * 60)
        self.assertIn('Resend relay items %s to the management session, unchanged' % first, reason)
        # Seen with real Claude Code: a peer message identical to the sender's previous one is
        # dropped at the receiver's inbox, so each resend's ref line carries its count.
        self.assertIn('ref: <id> (resend 1)', reason)
        self.assertNotIn(rid, reason)
        reason = self.stop(FRI_12 + 31 * 60)
        self.assertIn('Resend relay items %s to the management session' % rid, reason)
        self.assertNotIn(first, reason)
        self.assertEqual(self.stop(FRI_12 + 40 * 60), '')
        second = self.stop(FRI_12 + 60 * 60)
        self.assertIn(first, second)
        self.assertIn('ref: <id> (resend 2)', second)
        self.assertIn(rid, self.stop(FRI_12 + 62 * 60))
        for minutes in (100, 200, 300):
            self.assertEqual(self.stop(FRI_12 + minutes * 60), '')

    def test_unanswered_question_blocks_work_once(self):
        self.brief(FRI_12)
        rid = self.add(to='work', kind='question', text='QUESTION q3\nWhen does export ship?')
        reason = self.stop(FRI_12 + 60)
        self.assertIn('Answer question q3', reason)
        self.assertIn(rid, reason)
        self.assertEqual(self.stop(FRI_12 + 120), '')
        relay.ack(self.directory(), self.add(to='work', kind='question', text='QUESTION q4\nAnd import?'),
                  now=FRI_12 + 130)
        self.assertEqual(self.stop(FRI_12 + 180), '')

    def test_stale_briefing_blocks_once_per_two_hours(self):
        reason = self.stop(FRI_12)
        self.assertIn('briefing', reason)
        self.assertIn(str(self.directory() / 'briefing.md'), reason)
        self.brief(at(4, 9))
        self.assertEqual(self.stop(FRI_12 + 60), '')
        self.assertIn('as of', self.stop(at(4, 14, 1)))
        self.brief(at(4, 14, 30))
        self.assertEqual(self.stop(at(4, 16, 5)), '')
        # The management session runs no clock.
        self.assertEqual(self.stop(FRI_18 + 3600, role='management'), '')


    def test_quiet_ask_does_not_use_up_evening_status(self):
        relay.ack(self.directory(), self.add(when=at(1, 10)), now=at(1, 11))  # Tuesday
        self.brief(FRI_18)
        self.assertIn('one-line STATUS', self.stop(FRI_12))
        self.assertIn("Send today's STATUS facts", self.stop(FRI_18))
        self.assertEqual(self.stop(FRI_18 + 60), '')

    def test_unacked_warning_after_both_resends_asks_alert_once(self):
        self.brief(FRI_12 + 86400)
        warning = self.add(kind='warning', text='FOR DECIDER: WARNING\nExport may slip to Monday.')
        done = self.add()
        for rid in (warning, done):
            relay.sent(self.directory(), rid, 'delivered', now=FRI_12)
        first = self.stop(FRI_12 + 31 * 60)
        self.assertIn(warning, first)
        self.assertNotIn('squad alert', first)
        second = self.stop(FRI_12 + 62 * 60)
        self.assertIn(warning, second)
        self.assertNotIn('squad alert', second)
        alert = self.stop(FRI_12 + 93 * 60)
        self.assertIn("squad alert --text='TEXT'", alert)
        self.assertIn(warning, alert)
        self.assertIn('FOR DECIDER: WARNING', alert)
        self.assertNotIn(done, alert)
        for minutes in (130, 200, 300):
            self.assertEqual(self.stop(FRI_12 + minutes * 60), '')

    def test_counters_written_only_after_the_reply_is_built(self):
        self.brief(FRI_12 + 86400)
        rid = self.add()
        relay.sent(self.directory(), rid, 'delivered', now=FRI_12)
        payload = json.dumps({'session_id': self.ids('work')[1], 'stop_hook_active': False})
        with mock.patch.dict(os.environ, self.env('work', now=FRI_12 + 31 * 60)), \
                mock.patch.object(pm_sessions, 'briefing_ask', side_effect=RuntimeError('injected')):
            with self.assertRaises(RuntimeError):
                pm_sessions.stop_hook(payload)
        self.assertNotIn('resend_asks', relay.items(self.directory())[rid])
        self.assertIn(rid, self.stop(FRI_12 + 31 * 60))

    def test_briefing_time_is_utc_by_command(self):
        reason = self.stop(FRI_12)
        self.assertIn("date -u +'%Y-%m-%d %H:%M'", reason)
        # Written in UTC, read in UTC, whatever the local zone.
        self.brief(FRI_12)
        env = self.env('work', now=FRI_12 + 3 * 3600, TZ='America/Los_Angeles')
        out = self.run_script(['bash', str(HOOKS / 'pm-hook.sh'), 'stop'],
                              {'session_id': self.ids('work')[1], 'stop_hook_active': False}, env)
        self.assertIn('over two hours old', out)
        for role in ('work', 'management'):
            self.assertIn('date -u', (self.directory() / (role + '.md')).read_text())

    def test_role_texts_check_seen_before_writing(self):
        for role in ('work', 'management'):
            self.assertIn('squad relay seen ID', (self.directory() / (role + '.md')).read_text())


class UnsavedWork(Hooks):
    """The unsaved-work warning goes to the work session only; one session behaves as before."""

    def setUp(self):
        super().setUp()
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        (self.project / 'notes.txt').write_text('unsaved\n')

    def warning(self, role=None, sid=None, launch=None):
        payload = {'session_id': sid or (self.ids(role)[1] if role in ('management', 'work') else 'x'),
                   'hook_event_name': 'Stop'}
        out = self.run_script(['bash', str(HOOKS / 'stop-dirty-tree.sh')], payload, self.env(role, launch))
        return json.loads(out).get('systemMessage', '') if out.strip() else ''

    def test_management_session_is_never_warned(self):
        self.assertEqual(self.warning('management'), '')

    def test_work_session_is_warned(self):
        self.assertIn('path(s) are unsaved on', self.warning('work'))

    def test_single_session_and_an_ordinary_one_are_warned_as_before(self):
        self.write_settings(pm_sessions='one')
        self.put_record('single', launch_id='one-launch', session_id='88888888-8888-4888-8888-888888888888')
        self.assertIn('path(s) are unsaved on',
                      self.warning('single', sid='88888888-8888-4888-8888-888888888888', launch='one-launch'))
        self.assertIn('path(s) are unsaved on', self.warning())

    def test_another_launch_with_the_management_variables_is_warned(self):
        # A session that inherited the variables is not the management session the record names.
        self.assertIn('path(s) are unsaved on', self.warning('management', launch='another-launch'))
        self.assertIn('path(s) are unsaved on',
                      self.warning('management', sid='55555555-5555-4555-8555-555555555555'))

    def test_unreadable_record_fails_open(self):
        (self.directory() / 'management.json').write_text('{not json')
        (self.directory() / 'work.json').write_text('{not json')
        self.assertEqual(self.warning('management', sid='x', launch='l'), '')
        self.assertIn('path(s) are unsaved on', self.warning('work', sid='x', launch='l'))


class ManagementPrompt(Hooks):
    def test_management_prompt_shows_unacked(self):
        self.assertEqual(self.prompt(FRI_12), '')
        report = self.add(when=FRI_12 - 600)
        question = self.add(to='work', kind='question', text='QUESTION q1\nWhen does export ship?', when=FRI_12 - 2400)
        context = self.prompt(FRI_12)
        self.assertIn(report, context)
        self.assertIn('FOR DECIDER: DONE', context)
        self.assertIn('q1', context)
        self.assertIn('40 minutes', context)
        self.assertIn('squad relay seen ID', context)
        self.assertIn('squad relay list --json', context)
        self.assertEqual(self.prompt(FRI_12, role='work'), '')
        relay.ack(self.directory(), report, now=FRI_12)
        relay.ack(self.directory(), question, now=FRI_12)
        self.assertEqual(self.prompt(FRI_12 + 60), '')


if __name__ == '__main__':
    unittest.main()
