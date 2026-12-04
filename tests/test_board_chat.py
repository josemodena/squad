"""Board chat, piece one: the rule, the switch, the settings and the session hooks.

Each hook runs as the harness runs it: bash, the hook input on standard input,
and an environment built here, against a temporary state directory. No model
is called and no real project or session is touched.
"""
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT/'plugins/claude-code/squad'
HOOKS = PLUGIN/'hooks/scripts'
RULE = PLUGIN/'docs/board-chat.md'
LABELS = ('DECISION', 'WARNING', 'DONE', 'STATUS', 'ANSWER')

sys.path.insert(0, str(PLUGIN/'scripts'))


class Fixture(unittest.TestCase):
    """A throwaway project with a settings file and a scratch root."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='squad-board-chat-')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.project = self.base/'project'
        (self.project/'.claude').mkdir(parents=True)
        self.scratch = self.base/'scratch'
        self.state = self.scratch/'board-chat'
        self.settings = self.project/'.claude/squad.local.md'
        self.write_settings('board_chat: on\n')

    def write_settings(self, extra=''):
        self.settings.write_text(
            '---\n'
            'repository: fixture/example\n'
            f'scratch_root: {self.scratch}\n'
            'project_manager_model: fixture-model\n'
            f'{extra}'
            '---\n'
            '\n'
            '# Notes\n'
            '\n'
            'board_chat: this line is body text, not a setting.\n')

    def env(self, board=True, **extra):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(('SQUAD_', 'CLAUDE'))}
        env = {k: v for k, v in env.items() if not k.startswith(('ZELLIJ', 'XDG_STATE'))}
        # The Stop hook's wait for the display hook is tested on its own
        # (test_board_session.TheStopWaitsForTheDisplay); elsewhere it is off.
        env.update(HOME=str(self.base), TZ='UTC', SQUAD_SETTINGS=str(self.settings),
                   CLAUDE_PLUGIN_ROOT=str(PLUGIN), CLAUDE_PROJECT_DIR=str(self.project),
                   SQUAD_BOARD_STOP_WAIT='0')
        if board:
            env['SQUAD_BOARD_STATE'] = str(self.state)
        env.update(extra)
        return env

    def hook(self, name, payload=None, **env):
        payload = payload if payload is not None else {'session_id': 'fixture', 'source': 'startup'}
        return subprocess.run(['bash', str(HOOKS/name)], input=json.dumps(payload), text=True,
                              capture_output=True, env=self.env(**env), cwd=self.project, timeout=60)

    def command(self, *args, **env):
        return subprocess.run(['bash', str(PLUGIN/'scripts/board-chat.sh'), *args], text=True,
                              capture_output=True, env=self.env(board=False, **env),
                              cwd=self.project, timeout=60)

    def front_matter(self):
        text = self.settings.read_text()
        return text.split('---\n')[1]


class TheRule(unittest.TestCase):
    def test_the_rule_is_one_short_file_that_defines_every_label(self):
        text = RULE.read_text()
        self.assertLessEqual(len(text), 2500)
        for label in LABELS:
            self.assertRegex(text, r'(?m)^' + label + r'\b', label + ' has no form')
        # The file is a system prompt: nothing in it may point at a private place.
        self.assertNotRegex(text, r'/home/|#\d+|https?://')


class Settings(Fixture):
    def load(self):
        script = ('. "$1/scripts/lib/settings.sh"; squad_load_settings; '
                  'printf "%s|%s|%s|%s\\n" "$SQUAD_BOARD_CHAT" "$SQUAD_BOARD_STATUS_TIME" '
                  '"$SQUAD_BOARD_QUIET_DAYS" "$SQUAD_BOARD_LOG_DAYS"')
        out = subprocess.run(['bash', '-c', script, '_', str(PLUGIN)], text=True,
                             capture_output=True, env=self.env(board=False), check=True)
        return out.stdout.strip()

    def test_defaults_leave_an_existing_project_off(self):
        self.write_settings()
        self.assertEqual(self.load(), 'off|17:30|2|30')

    def test_the_project_sets_its_own_values(self):
        self.write_settings('board_chat: on\nboard_status_time: "18:00"\n'
                            'board_quiet_days: 3\nboard_log_days: 10\n')
        self.assertEqual(self.load(), 'on|18:00|3|10')


class TheSwitch(Fixture):
    def mode(self):
        return (self.state/'mode').read_text().strip()

    def test_on_adds_the_key_to_the_front_matter_and_writes_the_mode(self):
        self.write_settings()
        result = self.command('on')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('board_chat: on\n', self.front_matter())
        self.assertEqual(self.mode(), 'on')
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        text = self.settings.read_text()
        self.assertIn('board_chat: this line is body text, not a setting.', text)
        self.assertTrue(text.startswith('---\nrepository: fixture/example\n'))

    def test_off_replaces_the_existing_line_and_nothing_else(self):
        self.write_settings('board_chat: on  # trial\nboard_log_days: 10\n')
        before = self.settings.read_text()
        self.assertEqual(self.command('off').returncode, 0)
        after = self.settings.read_text()
        self.assertIn('board_chat: off\n', self.front_matter())
        self.assertNotIn('trial', after)
        self.assertEqual(after.count('board_chat:'), before.count('board_chat:'))
        self.assertIn('board_log_days: 10\n', after)
        self.assertEqual(self.mode(), 'off')

    def test_switching_twice_keeps_one_key(self):
        self.write_settings()
        self.command('on'); self.command('on')
        self.assertEqual(self.front_matter().count('board_chat:'), 1)

    def test_status_reports_the_setting_the_mode_and_the_log(self):
        self.command('on')
        out = self.command('status')
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('Board chat: on', out.stdout)
        self.assertIn(str(self.state/'log'), out.stdout)
        self.command('off')
        self.assertIn('Board chat: off', self.command('status').stdout)
        self.assertEqual(self.front_matter().count('board_chat:'), 1)

    def test_status_does_not_create_state(self):
        self.command('status')
        self.assertFalse(self.state.exists())

    def test_an_unknown_word_is_refused_and_changes_nothing(self):
        before = self.settings.read_text()
        result = self.command('maybe')
        self.assertEqual(result.returncode, 2)
        self.assertIn('on|off|status', result.stderr)
        self.assertEqual(self.settings.read_text(), before)

    def test_a_project_without_settings_gets_an_error(self):
        result = self.command('on', SQUAD_SETTINGS=str(self.base/'missing.md'))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.state.exists())

    def test_the_cli_routes_it_for_claude_code_only(self):
        env = self.env(board=False)
        ok = subprocess.run([str(ROOT/'bin/squad'), '--harness', 'claude-code', 'board-chat', 'status'],
                            text=True, capture_output=True, env=env, cwd=self.project)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn('Board chat: on', ok.stdout)
        refused = subprocess.run([str(ROOT/'bin/squad'), '--harness', 'codex', 'board-chat', 'status'],
                                 text=True, capture_output=True, env=env, cwd=self.project)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('Claude Code', refused.stderr)


def record(when, kind='message', visible=False, label='', text='', origin='auto'):
    return {'v': 1, 'ts': when.strftime('%Y-%m-%dT%H:%M:%SZ'), 'sid': 'fixture', 'pid': 'p',
            'kind': kind, 'origin': origin, 'visible': visible, 'label': label, 'gate': '',
            'text': text}


class SessionStart(Fixture):
    def setUp(self):
        super().setUp()
        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

    def log(self, *records, day=None, raw=()):
        day = day or self.now
        path = self.state/'log'/(day.strftime('%Y-%m-%d')+'.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as f:
            for r in records:
                f.write(json.dumps(r)+'\n')
            for line in raw:
                f.write(line+'\n')
        return path

    def test_a_session_without_board_state_is_untouched(self):
        result = self.hook('board-session.sh', board=False)
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertFalse(self.state.exists())

    def test_it_writes_the_mode_and_the_config(self):
        import wake
        result = self.hook('board-session.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.state/'mode').read_text().strip(), 'on')
        config = dict(line.split('=', 1) for line in (self.state/'config').read_text().splitlines())
        self.assertEqual(config['status_time'], '17:30')
        self.assertEqual(config['quiet_days'], '2')
        self.assertEqual(config['log_days'], '30')
        self.assertEqual(config['wake_marker'], wake.MARKER)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)

    def test_an_empty_log_still_gives_the_one_line(self):
        out = self.hook('board-session.sh').stdout
        first = out.splitlines()[0]
        self.assertTrue(first.startswith('Board chat is on. Unlabelled text is hidden and logged in '))
        self.assertIn(str(self.state/'log'), first)
        self.assertIn('Last STATUS: none', first)
        self.assertIn(str(RULE), out)

    def test_shown_messages_come_first_newest_first_then_hidden_entries(self):
        two_days = self.now - dt.timedelta(days=2)
        eight_days = self.now - dt.timedelta(days=8)
        self.log(record(eight_days, visible=True, label='DONE', text='DONE: too old to read back.'),
                 day=eight_days)
        self.log(record(two_days, visible=True, label='STATUS', text='STATUS: the export is on track.'),
                 day=two_days)
        self.log(record(self.now - dt.timedelta(minutes=30), kind='prompt', origin='typed',
                        text='Can you check the export?\nSecond line of the prompt.'),
                 record(self.now - dt.timedelta(minutes=20), text='Review passed; merging next.'),
                 record(self.now - dt.timedelta(minutes=10), visible=True, label='ANSWER', origin='typed',
                        text='ANSWER: Yes, the export holds.\nNeed from you: nothing.'),
                 raw=('{not json', ''))
        result = self.hook('board-session.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn('Last STATUS: ' + two_days.strftime('%Y-%m-%d'), out.splitlines()[0])
        answer, status = out.index('ANSWER: Yes'), out.index('STATUS: the export')
        note, prompt = out.index('Review passed'), out.index('Can you check the export?')
        self.assertLess(answer, status)
        self.assertLess(status, note)
        self.assertLess(note, prompt)
        self.assertIn('Need from you: nothing.', out)
        self.assertNotIn('Second line of the prompt', out)
        self.assertNotIn('too old', out)
        self.assertRegex(out, r'\d\d:\d\d message auto: Review passed')

    def test_an_agent_notification_is_read_back_as_its_summary(self):
        self.log(record(self.now, kind='prompt', text='<task-notification>\n<task-id>a1</task-id>\n'
                        '<status>completed</status>\n<summary>Agent "export review" completed</summary>'))
        self.assertIn('prompt auto: Agent "export review" completed', self.hook('board-session.sh').stdout)

    def test_a_long_note_is_cut_and_the_output_stays_under_the_cap(self):
        self.log(record(self.now, text='x'*1000))
        out = self.hook('board-session.sh').stdout
        self.assertNotIn('x'*301, out)
        self.assertIn('x'*290, out)

    def test_a_large_log_stays_under_the_cap_and_keeps_the_shown_messages(self):
        path = self.state/'log'/(self.now.strftime('%Y-%m-%d')+'.jsonl')
        path.parent.mkdir(parents=True)
        line = json.dumps(record(self.now - dt.timedelta(hours=1), text='routine note '*40))+'\n'
        with path.open('w') as f:
            f.write(line*(20_000_000//len(line)))
        self.log(record(self.now, visible=True, label='WARNING', text='WARNING: the date may slip.'))
        started = time.monotonic()
        result = self.hook('board-session.sh')
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLessEqual(len(result.stdout), 9000)
        self.assertIn('WARNING: the date may slip.', result.stdout)
        self.assertIn('routine note', result.stdout)
        self.assertLess(elapsed, 15, 'the hook has a 20 second timeout')

    def test_mode_off_in_the_settings_says_so_in_one_line(self):
        self.write_settings('board_chat: off\n')
        self.log(record(self.now, visible=True, label='DONE', text='DONE: not read back when off.'))
        out = self.hook('board-session.sh').stdout
        self.assertEqual((self.state/'mode').read_text().strip(), 'off')
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn('off', out)
        self.assertNotIn('not read back', out)

    def test_unreadable_settings_print_nothing_and_keep_the_mode(self):
        self.state.mkdir(parents=True)
        (self.state/'mode').write_text('on\n')
        result = self.hook('board-session.sh', SQUAD_SETTINGS=str(self.base/'missing.md'))
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertEqual((self.state/'mode').read_text().strip(), 'on')

    def test_it_runs_for_resume_clear_and_compact_too(self):
        for source in ('resume', 'clear', 'compact'):
            out = self.hook('board-session.sh', {'session_id': 'fixture', 'source': source}).stdout
            self.assertTrue(out.startswith('Board chat is on.'), source)


class PreCompact(Fixture):
    def test_nothing_without_board_state(self):
        result = self.hook('board-precompact.sh', {'trigger': 'manual'}, board=False)
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_it_steers_the_summary_when_on(self):
        out = self.hook('board-precompact.sh', {'trigger': 'auto'}).stdout
        self.assertTrue(out.strip())
        self.assertLess(len(out), 1500)
        for word in ('label', 'DECISION', 'work log'):
            self.assertIn(word, out)

    def test_nothing_when_the_mode_is_off(self):
        self.state.mkdir(parents=True)
        (self.state/'mode').write_text('off\n')
        result = self.hook('board-precompact.sh', {'trigger': 'manual'})
        self.assertEqual((result.returncode, result.stdout), (0, ''))


class HookConfiguration(unittest.TestCase):
    def setUp(self):
        self.hooks = json.loads((PLUGIN/'hooks/hooks.json').read_text())['hooks']

    def group(self, event, script):
        groups = [g for g in self.hooks[event] if any(script in h['command'] for h in g['hooks'])]
        self.assertEqual(len(groups), 1, script)
        self.assertEqual(len(groups[0]['hooks']), 1, script + ' shares its group')
        return groups[0]

    def test_session_start_runs_for_the_pm_sources_but_not_a_fork(self):
        group = self.group('SessionStart', 'board-session.sh')
        sources = group['matcher'].split('|')
        self.assertEqual(sorted(sources), ['clear', 'compact', 'resume', 'startup'])
        self.assertLessEqual(group['hooks'][0]['timeout'], 20)

    def test_pre_compact_has_its_own_entry_beside_the_hand_over(self):
        self.group('PreCompact', 'board-precompact.sh')
        self.group('PreCompact', 'pre-compact.sh')
        board = self.group('PreCompact', 'board-precompact.sh')['hooks'][0]
        self.assertNotIn('onFailure', board, 'a failed steer must never block compaction')

    def test_the_board_hooks_use_no_python(self):
        for name in ('board-session.sh', 'board-precompact.sh'):
            self.assertNotRegex((HOOKS/name).read_text(), r'\bpython3?\b', name)


if __name__ == '__main__':
    unittest.main()
