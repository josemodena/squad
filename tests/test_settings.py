"""Settings retired with board chat, and a project that still has them (Claude Code).

Board chat (the hooks that hid every unlabelled Project Manager message) is
gone. A project whose settings file still says `board_chat` or
`board_log_days` starts as before: the keys are read without error, ignored,
and named once, in one line at session start and as a doctor NOTE, with what
replaces them. `board_status_time` and `board_quiet_days` are read for one
release when `status_time` and `quiet_days` are unset.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_pm_sessions import PLUGIN, ROOT, Fixture
import pm_sessions

HOOKS = PLUGIN / 'hooks/scripts'
OLD = {'board_chat': 'on', 'board_log_days': '14'}


class Project(Fixture):
    settings_values = {'pm_sessions': 'one', **OLD}

    def setUp(self):
        super().setUp()
        (self.bin / 'gh').write_text('#!/bin/sh\nexit 1\n')
        (self.bin / 'gh').chmod(0o755)

    def env(self, **extra):
        env = dict(os.environ, SQUAD_SETTINGS=str(self.settings_file), CLAUDE_PLUGIN_ROOT=str(PLUGIN),
                   PYTHONDONTWRITEBYTECODE='1')
        env.update(extra)
        return env


class OldSettings(Project):
    def session_start(self, **extra):
        out = subprocess.run(['bash', str(HOOKS / 'session-start.sh')], input=json.dumps(
            {'session_id': 's-1', 'source': 'startup', 'hook_event_name': 'SessionStart'}), text=True,
            capture_output=True, env=self.env(**extra), cwd=str(self.project), timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def notices(self, text):
        return [line for line in text.splitlines() if 'board_chat' in line or 'board_log_days' in line]

    def test_board_chat_ignored_with_note(self):
        lines = self.notices(self.session_start())
        self.assertEqual(len(lines), 1, lines)
        self.assertIn('retired', lines[0])
        self.assertIn('board_chat', lines[0])
        self.assertIn('board_log_days', lines[0])
        self.assertIn('pm_sessions: two', lines[0])

    def test_only_the_keys_present_are_named(self):
        self.write_settings(pm_sessions='one', board_chat='off')
        lines = self.notices(self.session_start())
        self.assertEqual(len(lines), 1, lines)
        self.assertNotIn('board_log_days', lines[0])

    def test_no_notice_without_the_old_keys(self):
        self.write_settings(pm_sessions='one')
        out = self.session_start()
        self.assertEqual(self.notices(out), [])
        self.assertNotIn('retired', out)

    def test_two_sessions_with_old_settings_also_start_with_the_note(self):
        self.write_settings(pm_sessions='two', **OLD)
        self.assertEqual(len(self.notices(self.session_start())), 1)

    def test_start_with_board_chat_on_passes_no_rule_and_no_board_state(self):
        for mode in ('one', 'two'):
            with self.subTest(mode=mode):
                self.write_settings(pm_sessions=mode, **OLD)
                plan = pm_sessions.start(self.config(), dry_run=True)
                for role in plan['roles']:
                    joined = ' '.join(role['argv'])
                    self.assertNotIn('docs/board-chat.md', joined)
                    self.assertFalse(any(k.startswith('SQUAD_BOARD') for k in role['env']['set']), role['env'])
                    if role['role'] == 'single':
                        self.assertNotIn('--append-system-prompt-file', role['argv'])

    def test_packaged_start_script_runs_with_old_settings(self):
        out = subprocess.run(['bash', str(PLUGIN / 'scripts/start.sh'), 'delivery', '--dry-run'],
                             cwd=str(self.project), env=self.env(), text=True, capture_output=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        argv = json.loads(out.stdout)['roles'][0]['argv']
        self.assertNotIn('--append-system-prompt-file', argv)

    def test_legacy_meeting_launch_ignores_board_chat(self):
        self.write_settings(pm_sessions='one', meeting_zellij_session='fixture', **OLD)
        out = subprocess.run(['bash', str(PLUGIN / 'scripts/meeting.sh'), 'start', 'pm', '--dry-run'],
                             cwd=str(self.project), env=self.env(), text=True, capture_output=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn('--append-system-prompt-file', json.loads(out.stdout)['command'])

    def test_doctor_notes_the_retired_keys_and_the_fallbacks(self):
        self.write_settings(pm_sessions='one', board_status_time='09:00', **OLD)
        out = subprocess.run([sys.executable, str(PLUGIN / 'scripts/pm_cli.py'), 'doctor'], env=self.env(),
                             cwd=str(self.project), text=True, capture_output=True, timeout=60)
        self.assertIn(out.returncode, (0, 1), out.stderr)
        notes = [line for line in out.stdout.splitlines() if line.startswith('NOTE')]
        retired = [line for line in notes if 'board_chat' in line]
        self.assertEqual(len(retired), 1, out.stdout)
        self.assertIn('board_log_days', retired[0])
        self.assertIn('pm_sessions: two', retired[0])
        self.assertTrue(any('board_status_time' in line and 'status_time' in line.replace('board_status_time', '')
                            for line in notes), out.stdout)
        self.assertFalse(any(line.startswith('FAIL') and 'board' in line for line in out.stdout.splitlines()))
        # With one session the key does nothing: the note must not say to rename it.
        one = [line for line in notes if line.startswith('NOTE board_status_time')]
        self.assertEqual(len(one), 1, out.stdout)
        self.assertIn('only with pm_sessions: two', one[0])
        self.assertNotIn('rename it', one[0])
        self.write_settings(pm_sessions='two', board_status_time='09:00')
        out = subprocess.run([sys.executable, str(PLUGIN / 'scripts/pm_cli.py'), 'doctor'], env=self.env(),
                             cwd=str(self.project), text=True, capture_output=True, timeout=60)
        two = [line for line in out.stdout.splitlines() if line.startswith('NOTE board_status_time')]
        self.assertEqual(len(two), 1, out.stdout)
        self.assertIn('rename it', two[0])

    def test_file_keys_reads_crlf_and_dots_closed_front_matter(self):
        for text in ('---\r\nboard_chat: on\r\nstatus_time: "09:00"\r\n---\r\nbody\r\n',
                     '---\nboard_chat: on\nstatus_time: "09:00"\n...\nbody: no\n',
                     '---\r\nboard_chat: on\r\nstatus_time: "09:00"\r\n...\r\nbody: no\r\n'):
            path = self.project / 'crlf.md'
            path.write_bytes(text.encode())
            keys = pm_sessions.file_keys({'settings_file': str(path)})
            self.assertEqual(keys, {'board_chat', 'status_time'}, repr(text))

    def test_doctor_says_nothing_of_board_chat_without_the_keys(self):
        self.write_settings(pm_sessions='one')
        out = subprocess.run([sys.executable, str(PLUGIN / 'scripts/pm_cli.py'), 'doctor'], env=self.env(),
                             cwd=str(self.project), text=True, capture_output=True, timeout=60)
        self.assertNotIn('board_', out.stdout)

    def test_the_retired_commands_say_what_replaces_them(self):
        for command in (['board-chat', 'on'], ['log', '--shown']):
            out = subprocess.run([str(ROOT / 'bin/squad'), '--harness', 'claude-code', *command], env=self.env(),
                                 cwd=str(self.project), text=True, capture_output=True, timeout=60)
            self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
            self.assertIn('retired', out.stderr)
            self.assertIn('pm_sessions: two', out.stderr)
        self.assertNotIn('board-chat', (ROOT / 'bin/squad').read_text().split("'''")[1])

    def test_old_status_keys_read_as_fallback(self):
        self.write_settings(pm_sessions='two', board_status_time='09:15', board_quiet_days='4')
        config = self.config()
        self.assertEqual(pm_sessions.setting(config, 'status_time', '17:30'), '09:15')
        self.assertEqual(pm_sessions.setting(config, 'quiet_days', '2'), '4')
        self.write_settings(pm_sessions='two', board_status_time='09:15', status_time='18:00')
        self.assertEqual(pm_sessions.setting(self.config(), 'status_time', '17:30'), '18:00')
        self.write_settings(pm_sessions='two')
        self.assertEqual(pm_sessions.setting(self.config(), 'status_time', '17:30'), '17:30')


class DirtyTree(unittest.TestCase):
    """The unsaved-work warning is a plain systemMessage again, whatever the old board state says."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.project = self.base / 'project'
        (self.project / '.claude').mkdir(parents=True)
        (self.project / '.claude/squad.local.md').write_text(
            '---\nrepository: example/demo\nboard_chat: on\n---\n')
        subprocess.run(['git', 'init', '-q'], cwd=self.project, check=True)
        (self.project / 'notes.txt').write_text('unsaved\n')
        # A board state left by 0.9.x, mode on: the warning must not go there.
        self.state = self.base / 'board-chat'
        self.state.mkdir()
        (self.state / 'mode').write_text('on\n')

    def test_stop_dirty_tree_warns_without_board_lib(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('SQUAD_', 'CLAUDE', 'GIT_'))}
        env.update(SQUAD_BOARD_STATE=str(self.state), PYTHONDONTWRITEBYTECODE='1')
        out = subprocess.run(['bash', str(HOOKS / 'stop-dirty-tree.sh')], input='{"session_id": "s-1"}',
                             text=True, capture_output=True, env=env, cwd=self.project, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('unsaved', json.loads(out.stdout)['systemMessage'])
        self.assertFalse((self.state / 'feedback').exists())
        self.assertNotIn('lib/board.sh', (HOOKS / 'stop-dirty-tree.sh').read_text())
        self.assertFalse((PLUGIN / 'scripts/lib/board.sh').exists())


class Housekeeping(Project):
    """The old board chat state folder goes 30 days after its last write; a newer one is kept."""

    def run_housekeeping(self, *args):
        return subprocess.run(['bash', str(PLUGIN / 'scripts/housekeeping.sh'), '--skip-docker', *args],
                              text=True, capture_output=True, env=self.env(), cwd=str(self.project), timeout=120)

    def make_state(self, days_old):
        state = self.base / 'scratch/board-chat'
        (state / 'log').mkdir(parents=True, exist_ok=True)
        day = state / 'log/2026-11-01.jsonl'
        day.write_text('{}\n')
        stamp = __import__('time').time() - days_old * 86400
        for path in (day, state / 'log', state):
            os.utime(path, (stamp, stamp))
        return state

    def test_an_old_state_folder_is_listed_then_removed(self):
        state = self.make_state(31)
        dry = self.run_housekeeping('--dry-run')
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn('would remove', dry.stdout)
        self.assertTrue(state.exists())
        real = self.run_housekeeping()
        self.assertEqual(real.returncode, 0, real.stdout + real.stderr)
        self.assertFalse(state.exists())

    def test_a_recent_state_folder_is_kept(self):
        state = self.make_state(3)
        real = self.run_housekeeping()
        self.assertEqual(real.returncode, 0, real.stdout + real.stderr)
        self.assertTrue(state.exists())
        self.assertIn('kept', real.stdout)


if __name__ == '__main__':
    unittest.main()
