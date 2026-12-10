"""squad relay: the write-ahead relay between the management and work sessions.

Every message is written to the relay with an id before it is sent; the
receiver acknowledges it after acting on it, and a second delivery of an
acknowledged id is a duplicate that writes nothing.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'plugins/claude-code/squad/scripts'
sys.path.insert(0, str(SCRIPTS))
import relay  # noqa: E402

FRIDAY_NOON_UTC = 1796385600  # 2026-12-04 12:00 UTC, a Friday


class Relay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.project = self.base / 'project'
        (self.project / '.claude').mkdir(parents=True)
        self.settings = self.project / '.claude/squad.local.md'
        self.settings.write_text('---\nrepository: example/project\nscratch_root: %s\n---\n' % (self.base / 'scratch'))
        self.directory = self.base / 'scratch/runtime/pm'

    def cli(self, *args, now=FRIDAY_NOON_UTC, tz='UTC', check=True, via_squad_sh=False):
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.base), 'SQUAD_SETTINGS': str(self.settings),
               'SQUAD_PM_NOW': str(now), 'TZ': tz, 'PYTHONDONTWRITEBYTECODE': '1'}
        argv = (['bash', str(SCRIPTS / 'squad.sh'), 'relay'] if via_squad_sh
                else [sys.executable, str(SCRIPTS / 'relay.py')])
        out = subprocess.run(argv + list(args), text=True, capture_output=True, env=env,
                             cwd=str(self.project), timeout=30)
        if check:
            self.assertEqual(out.returncode, 0, out.stderr)
        return out

    def message(self, text, name='m.txt'):
        path = self.base / name
        path.write_text(text)
        return str(path)

    def add(self, to='management', kind='done', text='FOR DECIDER: DONE\nUsers can now export.', **kw):
        return self.cli('add', '--to', to, '--kind', kind, '--file', self.message(text), **kw).stdout.strip()

    def items(self):
        return relay.items(self.directory)

    def test_add_takes_the_text_inline(self):
        # The management session runs in default permission mode: a file to write first
        # would be a permission prompt, so --text keeps an unattended turn prompt-free.
        rid = self.cli('add', '--to', 'work', '--kind', 'question', '--text', 'QUESTION q1\nWhat is due?').stdout.strip()
        self.assertEqual(self.items()[rid]['text'], 'QUESTION q1\nWhat is due?')
        both = self.cli('add', '--to', 'work', '--kind', 'question', '--text', 'x', '--file', self.message('y'), check=False)
        self.assertNotEqual(both.returncode, 0)
        self.assertNotEqual(self.cli('add', '--to', 'work', '--kind', 'question', check=False).returncode, 0)

    def test_add_refuses_empty_text(self):
        for source in (['--text', ''], ['--text', ' \n'], ['--file', self.message('\n\n')]):
            with self.subTest(source=source):
                out = self.cli('add', '--to', 'work', '--kind', 'question', *source, check=False)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn('empty', out.stderr)
        self.assertEqual(self.items(), {})

    def test_add_takes_a_text_that_starts_with_a_dash(self):
        rid = self.cli('add', '--to', 'work', '--kind', 'question', '--text=- one\n- two').stdout.strip()
        self.assertEqual(self.items()[rid]['text'], '- one\n- two')
        rid = self.cli('add', '--to', 'work', '--kind', 'question', '--', '-- not an option').stdout.strip()
        self.assertEqual(self.items()[rid]['text'], '-- not an option')

    def test_ack_tells_the_management_session_to_end_its_turn_with_the_mark(self):
        # Seen in the real run: after acking, the harness asked for output and the management
        # session wrote its labelled message a second time. The ack line sits in context then.
        rid = self.add(to='management', kind='done')
        out = self.cli('ack', rid).stdout.strip().splitlines()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0], 'acked %s: your message for it is written; end the turn with \u00b7 alone, '
                                 'and if asked for output, write \u00b7 only.' % rid)
        # The work session acts on an item and goes on working: its ack stays plain.
        work = self.add(to='work', kind='instruction', text='FROM DECIDER: INSTRUCTION\nPause.')
        self.assertEqual(self.cli('ack', work).stdout.strip(), 'acked ' + work)

    def test_add_list_ack_roundtrip(self):
        rid = self.add()
        self.assertEqual(rid, 'r-20261204-0001')
        self.assertEqual(self.add(), 'r-20261204-0002')
        item = self.items()[rid]
        self.assertEqual((item['to'], item['kind'], item['sends']), ('management', 'done', 0))
        self.assertEqual(item['text'], 'FOR DECIDER: DONE\nUsers can now export.')
        self.assertEqual(item['added_at'], FRIDAY_NOON_UTC)
        listed = json.loads(self.cli('list', '--to', 'management', '--unacked', '--json', via_squad_sh=True).stdout)
        self.assertEqual([i['id'] for i in listed], [rid, 'r-20261204-0002'])
        self.cli('sent', rid, '--result', 'delivered', now=FRIDAY_NOON_UTC + 5)
        self.assertTrue(self.cli('ack', rid, now=FRIDAY_NOON_UTC + 60).stdout.startswith('acked %s: ' % rid))
        item = self.items()[rid]
        self.assertEqual((item['sends'], item['result'], item['last_sent_at'], item['acked_at']),
                         (1, 'delivered', FRIDAY_NOON_UTC + 5, FRIDAY_NOON_UTC + 60))
        listed = json.loads(self.cli('list', '--unacked', '--json').stdout)
        self.assertEqual([i['id'] for i in listed], ['r-20261204-0002'])
        self.assertIn('r-20261204-0002', self.cli('list').stdout)
        # Every line is one JSON object; later lines for an id override earlier ones.
        for line in (self.directory / 'relay.jsonl').read_text().splitlines():
            self.assertIsInstance(json.loads(line), dict)
        # Unknown ids, kinds and roles are refused.
        self.assertNotEqual(self.cli('ack', 'r-20261204-0099', check=False).returncode, 0)
        self.assertNotEqual(self.cli('add', '--to', 'work', '--kind', 'status', '--file', self.message('x'),
                                     check=False).returncode, 0)
        self.assertNotEqual(self.cli('add', '--to', 'elsewhere', '--kind', 'done', '--file', self.message('x'),
                                     check=False).returncode, 0)

    def test_ack_is_idempotent(self):
        rid = self.add()
        self.assertEqual(relay.ack(self.directory, rid, now=100.0), 'acked')
        self.assertEqual(relay.ack(self.directory, rid, now=200.0), 'duplicate')
        self.assertEqual(self.items()[rid]['acked_at'], 100.0)

    def test_duplicate_delivery_writes_nothing(self):
        rid = self.add(to='work', kind='instruction', text='FROM DECIDER: INSTRUCTION\nPause the export work.')
        self.cli('ack', rid)
        before = (self.directory / 'relay.jsonl').read_bytes()
        out = self.cli('ack', rid, now=FRIDAY_NOON_UTC + 600)
        self.assertIn('duplicate', out.stdout)
        self.assertIn('write nothing', out.stdout)
        self.assertEqual((self.directory / 'relay.jsonl').read_bytes(), before)

    def test_concurrent_add_locked(self):
        path = self.message('FOR DECIDER: STATUS\nOn track.')
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.base), 'SQUAD_SETTINGS': str(self.settings),
               'SQUAD_PM_NOW': str(FRIDAY_NOON_UTC), 'TZ': 'UTC', 'PYTHONDONTWRITEBYTECODE': '1'}
        procs = [subprocess.Popen([sys.executable, str(SCRIPTS / 'relay.py'), 'add', '--to', 'management',
                                   '--kind', 'done', '--file', path], stdout=subprocess.PIPE, text=True, env=env)
                 for _ in range(12)]
        ids = [p.communicate(timeout=60)[0].strip() for p in procs]
        self.assertTrue(all(p.returncode == 0 for p in procs))
        self.assertEqual(len(set(ids)), 12)
        self.assertEqual(sorted(ids), ['r-20261204-%04d' % n for n in range(1, 13)])
        lines = (self.directory / 'relay.jsonl').read_text().splitlines()
        self.assertEqual(len(lines), 12)
        self.assertEqual(sorted(json.loads(line)['id'] for line in lines), sorted(ids))

    def test_status_kind_writes_sent_stamp(self):
        self.add(kind='done')
        self.assertEqual(list(self.directory.glob('status-sent-*')), [])
        # 12:00 UTC on Friday is already Saturday in Auckland: the stamp carries the local date.
        self.add(kind='status', text='FOR DECIDER: STATUS\nOn track.', tz='Pacific/Auckland')
        self.assertEqual([p.name for p in self.directory.glob('status-sent-*')], ['status-sent-2026-12-05'])

    def test_torn_last_line_does_not_swallow_next_add(self):
        first = self.add()
        # An earlier write cut off before its newline (a crash or a full disk).
        with (self.directory / 'relay.jsonl').open('a') as f:
            f.write('{"id": "r-20261204-0002", "to": "manag')
        rid = self.add()
        # The id in the torn fragment is never handed out again.
        self.assertEqual(rid, 'r-20261204-0003')
        listed = json.loads(self.cli('list', '--json').stdout)
        self.assertEqual([i['id'] for i in listed], [first, rid])
        self.assertTrue(self.cli('ack', rid).stdout.startswith('acked %s: ' % rid))
        self.assertEqual(self.add(), 'r-20261204-0004')

    def test_seen_answers_new_once_then_seen(self):
        rid = self.add(to='work', kind='instruction', text='FROM DECIDER: INSTRUCTION\nPause the export work.')
        out = self.cli('seen', rid, check=False, via_squad_sh=True)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, 'new'))
        out = self.cli('seen', rid, check=False)
        self.assertEqual((out.returncode, out.stdout.strip()), (3, 'seen'))
        # The ack stays idempotent after a check.
        self.assertEqual(self.cli('ack', rid).stdout.strip(), 'acked ' + rid)
        self.assertIn('duplicate', self.cli('ack', rid).stdout)
        # An id acked without a check is seen too; an unknown id is refused.
        other = self.add()
        self.cli('ack', other)
        out = self.cli('seen', other, check=False)
        self.assertEqual((out.returncode, out.stdout.strip()), (3, 'seen'))
        out = self.cli('seen', 'r-20261204-0099', check=False)
        self.assertEqual(out.returncode, 1)
        self.assertIn('no relay item', out.stderr)

    def test_concurrent_seen_answers_new_once(self):
        rid = self.add()
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.base), 'SQUAD_SETTINGS': str(self.settings),
               'SQUAD_PM_NOW': str(FRIDAY_NOON_UTC), 'TZ': 'UTC', 'PYTHONDONTWRITEBYTECODE': '1'}
        procs = [subprocess.Popen([sys.executable, str(SCRIPTS / 'relay.py'), 'seen', rid],
                                  stdout=subprocess.PIPE, text=True, env=env) for _ in range(10)]
        answers = [p.communicate(timeout=60)[0].strip() for p in procs]
        self.assertEqual(sorted(answers), ['new'] + ['seen'] * 9)
        self.assertEqual(sorted(p.returncode for p in procs), [0] + [3] * 9)

    def test_alert_comments_the_file_on_the_sprint_issue(self):
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        log = self.base / 'gh.log'
        self.fake_gh(bin_dir, log, 'PRIVATE')
        env = {'PATH': str(bin_dir) + ':/usr/bin:/bin', 'HOME': str(self.base), 'SQUAD_SETTINGS': str(self.settings)}
        text = self.message('WARNING: the export may miss Friday.')
        out = subprocess.run(['bash', str(SCRIPTS / 'squad.sh'), 'alert', '--file', text, '--issue', '41'],
                             text=True, capture_output=True, env=env, cwd=str(self.project), timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('issue\ncomment\n41\n--repo\nexample/project\n--body-file\n' + text + '\n', log.read_text())
        out = subprocess.run(['bash', str(SCRIPTS / 'squad.sh'), 'alert'], text=True, capture_output=True,
                             env=env, cwd=str(self.project), timeout=30)
        self.assertNotEqual(out.returncode, 0)

    def fake_gh(self, bin_dir, log, visibility):
        # Logs its argv; a body read from standard input (--body-file -) is logged after "stdin:".
        (bin_dir / 'gh').write_text('#!/bin/sh\nprintf "%%s\\n" "$@" >> %s\n'
                                    'if [ "$1 $2" = "repo view" ]; then echo %s; fi\n'
                                    'for a in "$@"; do [ "$a" = - ] && { printf "stdin:" >> %s; cat >> %s; }; done\n'
                                    'exit 0\n' % (log, visibility, log, log))
        (bin_dir / 'gh').chmod(0o755)

    def test_alert_takes_its_text_inline_so_no_file_is_written(self):
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        log = self.base / 'gh.log'
        self.fake_gh(bin_dir, log, 'PRIVATE')
        env = {'PATH': str(bin_dir) + ':/usr/bin:/bin', 'HOME': str(self.base), 'SQUAD_SETTINGS': str(self.settings)}

        def alert(*args):
            log.write_text('')
            # --issue first: everything after -- is the text.
            return subprocess.run(['bash', str(SCRIPTS / 'squad.sh'), 'alert', '--issue', '41', *args], text=True,
                                  capture_output=True, env=env, cwd=str(self.project), timeout=30)
        for args, body in ((('--text', "WARNING: the owner's export may miss Friday."),
                            "WARNING: the owner's export may miss Friday."),
                           (('--text=-x leads with a dash',), '-x leads with a dash'),
                           (('--text', '--looks like a flag'), '--looks like a flag'),
                           (('--', '-- and after the separator'), '-- and after the separator')):
            with self.subTest(args=args):
                out = alert(*args)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn('issue\ncomment\n41\n--repo\nexample/project\n--body-file\n-\n', log.read_text())
                self.assertIn('stdin:' + body + '\n', log.read_text())
        for args in (('--text', ''), ('--text=  ',), ('--text',), ('--',)):
            with self.subTest(empty=args):
                out = alert(*args)
                self.assertNotEqual(out.returncode, 0)
                self.assertNotIn('comment', log.read_text())
        out = subprocess.run(['bash', str(SCRIPTS / 'squad.sh'), 'alert', '--file', str(self.base / 'x'), '--text', 'y'],
                             text=True, capture_output=True, env=env, cwd=str(self.project), timeout=30)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('one of', out.stderr)

    def test_alert_refuses_a_public_repository_unless_allowed(self):
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        log = self.base / 'gh.log'
        self.fake_gh(bin_dir, log, 'PUBLIC')
        env = {'PATH': str(bin_dir) + ':/usr/bin:/bin', 'HOME': str(self.base), 'SQUAD_SETTINGS': str(self.settings)}
        text = self.message('WARNING: the export may miss Friday.')
        argv = ['bash', str(SCRIPTS / 'squad.sh'), 'alert', '--file', text, '--issue', '41']
        out = subprocess.run(argv, text=True, capture_output=True, env=env, cwd=str(self.project), timeout=30)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('public', out.stderr)
        self.assertIn('alert_public_repository: allow', out.stderr)
        self.assertNotIn('comment', log.read_text())
        self.settings.write_text(self.settings.read_text().replace('---\n', '---\nalert_public_repository: allow\n', 1))
        out = subprocess.run(argv, text=True, capture_output=True, env=env, cwd=str(self.project), timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('issue\ncomment\n41\n', log.read_text())


if __name__ == '__main__':
    unittest.main()
