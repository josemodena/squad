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
        self.assertEqual(self.cli('ack', rid, now=FRIDAY_NOON_UTC + 60).stdout.strip(), 'acked ' + rid)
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

    def test_alert_comments_the_file_on_the_sprint_issue(self):
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        log = self.base / 'gh.log'
        (bin_dir / 'gh').write_text('#!/bin/sh\nprintf "%%s\\n" "$@" >> %s\n' % log)
        (bin_dir / 'gh').chmod(0o755)
        env = {'PATH': str(bin_dir) + ':/usr/bin:/bin', 'HOME': str(self.base), 'SQUAD_SETTINGS': str(self.settings)}
        text = self.message('WARNING: the export may miss Friday.')
        out = subprocess.run(['bash', str(SCRIPTS / 'squad.sh'), 'alert', '--file', text, '--issue', '41'],
                             text=True, capture_output=True, env=env, cwd=str(self.project), timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('issue\ncomment\n41\n--repo\nexample/project\n--body-file\n' + text + '\n', log.read_text())
        out = subprocess.run(['bash', str(SCRIPTS / 'squad.sh'), 'alert'], text=True, capture_output=True,
                             env=env, cwd=str(self.project), timeout=30)
        self.assertNotEqual(out.returncode, 0)


if __name__ == '__main__':
    unittest.main()
