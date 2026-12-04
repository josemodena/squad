"""Board chat in a Project Manager session that squad start did not launch.

A session started by typing claude in the conductor's tab has no
SQUAD_BOARD_STATE in its environment. Its session-start hook recognises it
as the PM's (interactive, in the conductor's zellij session and tab, board
chat on), records it by session id, and the other board hooks then act for
it. Everything else stays untouched. Also: squad board-chat status says, per
running session, whether its board hooks act, and the Stop hook waits for
the display hook to finish the turn's last message.

A fake zellij answers list-panes; no real session, model or zellij is used.
"""
import json
import os
from pathlib import Path
import subprocess
import time
import unittest

from test_board_chat import Fixture, HOOKS, PLUGIN, RULE

FAKE_ZELLIJ = r'''#!/usr/bin/env python3
import json, os, sys
print(json.dumps([
    {'id': 0, 'is_plugin': True, 'tab_name': 'lead'},
    {'id': 3, 'is_plugin': False, 'tab_name': 'lead'},
    {'id': 4, 'is_plugin': False, 'tab_name': 'other'},
]))
'''
HARNESS_COMM = Path('/proc/self/comm').read_text().strip()


class AdoptedFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.zellij = self.base/'zellij'
        self.zellij.write_text(FAKE_ZELLIJ)
        self.zellij.chmod(0o700)
        self.pointers = self.base/'pointers'
        self.write_settings('board_chat: on\nchief_of_staff: Lead\nconductor_session: sample\n')

    def env(self, board=False, **extra):
        values = dict(CLAUDE_CODE_ENTRYPOINT='cli', ZELLIJ_SESSION_NAME='sample', ZELLIJ_PANE_ID='3',
                      SQUAD_ZELLIJ=str(self.zellij), SQUAD_BOARD_SESSIONS=str(self.pointers),
                      SQUAD_HARNESS_COMM=HARNESS_COMM)
        values.update(extra)
        return super().env(board=board, **values)

    def start(self, sid='s1', source='startup', **env):
        return self.hook('board-session.sh', {'session_id': sid, 'source': source}, **env)

    def display(self, text, sid='s1', mid='m1', pid='p1', **env):
        return self.hook('board-display.sh', {
            'session_id': sid, 'transcript_path': '/dev/null', 'cwd': str(self.project), 'prompt_id': pid,
            'hook_event_name': 'MessageDisplay', 'message_id': mid, 'index': 0, 'final': True,
            'delta': text}, **env)

    def records(self):
        logs = sorted((self.state/'log').glob('*.jsonl')) if (self.state/'log').is_dir() else []
        return [json.loads(line) for path in logs for line in path.read_text().splitlines()]

    def hidden(self, result):
        return '"displayContent":""' in result.stdout.replace(' ', '')


class ASessionStartedByHandInThePMsTab(AdoptedFixture):
    def test_it_is_recognised_given_the_rule_and_recorded(self):
        result = self.start()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("runs in the Project Manager's tab", result.stdout)
        # No system prompt carries the rule for it, so the whole rule is given.
        self.assertIn(RULE.read_text().strip()[:400], result.stdout)
        self.assertEqual((self.pointers/'s1').read_text().strip(), str(self.state))
        registration = (self.state/'sessions/s1').read_text()
        self.assertIn('how=adopted\n', registration)
        self.assertIn('tab=lead\n', registration)
        self.assertIn('pid=%d\n' % os.getpid(), registration)
        self.assertEqual((self.state/'mode').read_text().strip(), 'on')

    def test_its_unlabelled_text_is_hidden_and_logged_and_a_label_shows(self):
        self.start()
        hidden = self.display('Reviewed the export branch; tests pass.', mid='m1')
        self.assertTrue(self.hidden(hidden), hidden.stdout)
        shown = self.display('ANSWER: The export ships on Friday.', mid='m2')
        self.assertEqual(shown.stdout.strip(), '')
        messages = [(r['visible'], r['label'], r['sid']) for r in self.records() if r['kind'] == 'message']
        self.assertEqual(messages, [(False, '', 's1'), (True, 'ANSWER', 's1')])

    def test_the_rule_comes_back_after_a_compaction(self):
        self.start()
        again = self.start(source='compact')
        self.assertIn(RULE.read_text().strip()[:400], again.stdout)

    def test_a_launched_session_is_registered_but_needs_no_pointer(self):
        result = self.start(board=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("runs in the Project Manager's tab", result.stdout)
        self.assertIn('how=launched\n', (self.state/'sessions/s1').read_text())
        self.assertFalse((self.pointers/'s1').exists())


class EveryOtherSessionIsLeftAlone(AdoptedFixture):
    def assert_untouched(self, **env):
        result = self.start(**env)
        self.assertEqual((result.returncode, result.stdout), (0, ''), env)
        self.assertFalse((self.pointers/'s1').exists(), env)
        shown = self.display('Reviewed the export branch.', **env)
        self.assertEqual(shown.stdout, '', env)
        self.assertFalse(self.state.exists() and any(self.state.iterdir()), env)

    def test_another_tab(self):
        self.assert_untouched(ZELLIJ_PANE_ID='4')

    def test_another_zellij_session(self):
        self.assert_untouched(ZELLIJ_SESSION_NAME='elsewhere')

    def test_outside_zellij(self):
        self.assert_untouched(ZELLIJ_SESSION_NAME='', ZELLIJ_PANE_ID='')

    def test_a_headless_run(self):
        self.assert_untouched(CLAUDE_CODE_ENTRYPOINT='sdk-cli')

    def test_a_legacy_meeting(self):
        self.assert_untouched(SQUAD_MEETING_ID='meeting-1')

    def test_board_chat_off(self):
        self.write_settings('board_chat: off\nchief_of_staff: Lead\nconductor_session: sample\n')
        self.assert_untouched()

    def test_a_pane_zellij_does_not_list(self):
        self.assert_untouched(ZELLIJ_PANE_ID='9')

    def test_a_recorded_session_id_does_not_cover_another(self):
        self.start()
        shown = self.display('Reviewed the export branch.', sid='s2')
        self.assertEqual(shown.stdout, '')

    def test_a_meeting_never_uses_a_pointer(self):
        self.start()
        shown = self.display('Reviewed the export branch.', SQUAD_MEETING_ID='meeting-1')
        self.assertEqual(shown.stdout, '')


class ARecordedSessionStartedElsewhereIsForgotten(AdoptedFixture):
    """A session recorded in the PM's tab and later resumed somewhere that is
    not the PM's tab: the record goes, so its text shows and its turns are
    not blocked. A tab that could not be read keeps it, so a compaction in
    the real PM does not drop out of board chat."""

    def assert_forgotten(self, **env):
        self.start()
        self.assertTrue((self.pointers/'s1').exists())
        result = self.start(source='resume', **env)
        self.assertEqual((result.returncode, result.stdout), (0, ''), env)
        self.assertFalse((self.pointers/'s1').exists(), env)
        self.assertFalse((self.state/'sessions/s1').exists(), env)
        shown = self.display('Reviewed the export branch.', mid='m9', **env)
        self.assertFalse(self.hidden(shown), (env, shown.stdout))
        self.hook('board-prompt.sh', {'session_id': 's1', 'prompt_id': 'p9', 'cwd': str(self.project),
                                       'hook_event_name': 'UserPromptSubmit', 'prompt': 'Is the export on time?'},
                  **env)
        stop = self.hook('board-stop.sh', {'session_id': 's1', 'prompt_id': 'p9', 'hook_event_name': 'Stop',
                                            'stop_hook_active': False, 'background_tasks': [], 'session_crons': [],
                                            'last_assistant_message': 'Reviewed the export branch.'}, **env)
        self.assertEqual(stop.stdout, '', env)

    def test_resumed_in_another_tab(self):
        self.assert_forgotten(ZELLIJ_PANE_ID='4')

    def test_resumed_headless(self):
        self.assert_forgotten(CLAUDE_CODE_ENTRYPOINT='sdk-cli')

    def test_resumed_outside_zellij(self):
        self.assert_forgotten(ZELLIJ_SESSION_NAME='', ZELLIJ_PANE_ID='')

    def test_resumed_in_another_zellij_session(self):
        self.assert_forgotten(ZELLIJ_SESSION_NAME='elsewhere')

    def test_a_tab_that_cannot_be_read_keeps_the_record(self):
        self.start()
        failing = self.base/'zellij-down'
        failing.write_text('#!/bin/sh\nexit 1\n')
        failing.chmod(0o700)
        again = self.start(source='compact', SQUAD_ZELLIJ=str(failing))
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual((self.pointers/'s1').read_text().strip(), str(self.state))
        self.assertTrue((self.state/'sessions/s1').exists())
        self.assertTrue(self.hidden(self.display('Reviewed the export branch.', mid='m9')))

    def test_another_session_id_keeps_its_record(self):
        self.start(sid='s1')
        self.start(sid='s2', source='startup', ZELLIJ_PANE_ID='4')
        self.assertTrue((self.pointers/'s1').exists())
        self.assertTrue(self.hidden(self.display('Reviewed the export branch.', sid='s1', mid='m9')))


class TheHookIsExecutable(unittest.TestCase):
    def test_board_session_keeps_its_executable_bit(self):
        self.assertTrue(os.access(HOOKS/'board-session.sh', os.X_OK))


class StatusSaysWhetherTheHooksAct(AdoptedFixture):
    """A stand-in harness process (sleep, renamed by SQUAD_HARNESS_COMM) runs
    in the project; the status reads /proc for it, as for a real session."""

    def harness(self, **env):
        process = subprocess.Popen(['sleep', '60'], cwd=self.project, env={**os.environ, **env})
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        for _ in range(50):
            if Path('/proc/%d/comm' % process.pid).read_text().strip() == 'sleep':
                break
            time.sleep(0.02)
        return process

    def status(self, **env):
        result = self.command('status', SQUAD_HARNESS_COMM='sleep', SQUAD_ZELLIJ=str(self.zellij),
                              CLAUDE_CODE_ENTRYPOINT='cli', **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def register(self, process, how='adopted'):
        stat = Path('/proc/%d/stat' % process.pid).read_text()
        started = stat[stat.rfind(')') + 2:].split()[19]
        (self.state/'sessions').mkdir(parents=True, exist_ok=True)
        (self.state/'sessions/s1').write_text('how=%s\npid=%d\nstarted=%s\nzellij=sample\npane=3\ntab=lead\nat=1\n'
                                              % (how, process.pid, started))

    def test_a_session_whose_hooks_never_recorded_it_is_not_active(self):
        process = self.harness(ZELLIJ_SESSION_NAME='sample', ZELLIJ_PANE_ID='3')
        out = self.status()
        self.assertIn('process %d' % process.pid, out)
        self.assertIn('board chat NOT ACTIVE', out)
        self.assertIn("It runs in the PM's tab 'lead' but its board hooks never recorded it", out)

    def test_a_session_in_another_tab_is_not_active_and_says_where(self):
        self.harness(ZELLIJ_SESSION_NAME='sample', ZELLIJ_PANE_ID='4')
        self.assertIn("It runs in tab 'other', not in the PM's tab 'lead'", self.status())

    def test_a_recorded_session_is_active(self):
        process = self.harness(ZELLIJ_SESSION_NAME='sample', ZELLIJ_PANE_ID='3')
        self.register(process)
        out = self.status(CLAUDE_PID=str(process.pid))
        self.assertIn("(this session): board chat ACTIVE, recognised in the PM's tab 'lead'", out)

    def test_a_record_of_an_earlier_process_with_the_same_id_does_not_count(self):
        process = self.harness(ZELLIJ_SESSION_NAME='sample', ZELLIJ_PANE_ID='3')
        self.register(process)
        text = (self.state/'sessions/s1').read_text().replace('started=', 'started=1')
        (self.state/'sessions/s1').write_text(text)
        self.assertIn('board chat NOT ACTIVE', self.status())

    def test_a_launched_session_is_active_by_its_environment(self):
        self.harness(SQUAD_BOARD_STATE=str(self.state))
        self.assertIn('board chat ACTIVE, launched by squad start', self.status())

    def test_no_session(self):
        self.assertIn('  none running', self.status())


class TheStopWaitsForTheDisplay(AdoptedFixture):
    """In a live session the harness ran the Stop hook while the display hook
    was still handling the last message: a shown ANSWER read as no reply, and
    the turn was continued to answer again."""

    def turn_with_late_display(self, wait, delay=0.5):
        self.start(board=True)
        (self.state/'config').write_text('status_time=off\nquiet_days=0\nlog_days=30\nwake_marker=x\n')
        self.hook('board-prompt.sh', {'session_id': 's1', 'prompt_id': 'p1', 'cwd': str(self.project),
                                       'hook_event_name': 'UserPromptSubmit', 'prompt': 'Is the export on time?'},
                  board=True)
        payload = {'session_id': 's1', 'prompt_id': 'p1', 'hook_event_name': 'Stop', 'stop_hook_active': False,
                   'last_assistant_message': 'ANSWER: Yes, it ships on Friday.', 'background_tasks': [],
                   'session_crons': []}
        stop = subprocess.Popen(['bash', str(HOOKS/'board-stop.sh')], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, cwd=self.project,
                                env=self.env(board=True, SQUAD_BOARD_STOP_WAIT=str(wait)))
        stop.stdin.write(json.dumps(payload))
        stop.stdin.close()
        stop.stdin = None  # Python 3.10 communicate() flushes a closed stdin otherwise
        time.sleep(delay)
        self.display('ANSWER: Yes, it ships on Friday.', pid='p1', board=True)
        out, _err = stop.communicate(timeout=30)
        return out

    def test_a_shown_answer_is_not_taken_for_no_reply(self):
        self.assertNotIn('saw no reply', self.turn_with_late_display(wait=30))

    def test_the_default_wait_outlasts_the_display_hooks_time_limit(self):
        hooks = json.loads((PLUGIN/'hooks/hooks.json').read_text())['hooks']
        display = max(h['timeout'] for group in hooks['MessageDisplay'] for h in group['hooks'])
        stop = [h['timeout'] for group in hooks['Stop'] for h in group['hooks'] if 'board-stop.sh' in h['command']]
        self.assertGreater(stop[0], display + 1)
        # A display hook that takes nearly its whole limit: the default wait
        # (SQUAD_BOARD_STOP_WAIT empty) still sees the message as shown.
        self.assertNotIn('saw no reply', self.turn_with_late_display(wait='', delay=display - 0.4))

    def test_without_the_wait_the_race_blocks_the_turn(self):
        self.assertIn('saw no reply', self.turn_with_late_display(wait=0))


if __name__ == '__main__':
    unittest.main()
