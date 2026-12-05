"""The status-line usage collector (Claude Code).

Each sample in fixtures/statusline is a status-line input shaped as Claude
Code's status-line documentation shows it (rate_limits.five_hour and
rate_limits.seven_day, each with used_percentage 0 to 100 and resets_at in Unix
epoch seconds). The collector runs as Claude Code would run it, a command with
the JSON on stdin, and the file it writes is then read by claude-quota, so the
two agree on the shape.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'plugins/claude-code/squad/scripts'
COLLECTOR = SCRIPTS / 'usage-statusline'
QUOTA = SCRIPTS / 'claude-quota'
SAMPLES = Path(__file__).resolve().parent / 'fixtures/statusline'


class Collector(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.usage = Path(self.tmp.name) / 'cache/claude-code/usage.json'
        self.env = {**os.environ, 'SQUAD_USAGE_FILE': str(self.usage),
                    'SQUAD_SETTINGS': str(Path(self.tmp.name) / 'no-settings.md'),
                    'SQUAD_MODEL_USAGE_FILE': str(Path(self.tmp.name) / 'no-model-usage.json'),
                    'SQUAD_RUNTIME_DIR': str(Path(self.tmp.name) / 'runtime'),
                    'PYTHONDONTWRITEBYTECODE': '1'}
        self.env.pop('SQUAD_QUOTA_FORCE', None)

    def collect(self, text, *args):
        return subprocess.run([sys.executable, str(COLLECTOR), *args], input=text, env=self.env,
                              capture_output=True, text=True)

    def sample(self, name, now_offsets=None):
        """The sample's text, with resets_at moved into the future when asked, so that
        claude-quota sees a live window."""
        data = json.loads((SAMPLES / name).read_text())
        if now_offsets:
            for window, offset in now_offsets.items():
                data['rate_limits'][window]['resets_at'] = int(time.time()) + offset
        return json.dumps(data)

    def test_subscriber_input_writes_both_windows(self):
        before = int(time.time())
        result = self.collect((SAMPLES / 'subscriber.json').read_text())
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, 'week 41% | 5h 24%\n')
        written = json.loads(self.usage.read_text())
        self.assertGreaterEqual(written['captured_at'], before)
        self.assertEqual(written['seven_day'], {'used_percentage': 41.2, 'resets_at': 1738857600})
        self.assertEqual(written['five_hour'], {'used_percentage': 23.5, 'resets_at': 1738425600})
        self.assertEqual(written['provider_windows'], [written['five_hour']])
        self.assertEqual(sorted(written), ['captured_at', 'five_hour', 'provider_windows', 'seven_day'])

    def test_weekly_only_input_has_no_short_window(self):
        result = self.collect((SAMPLES / 'weekly-only.json').read_text())
        self.assertEqual(result.stdout, 'week 7%\n')
        written = json.loads(self.usage.read_text())
        self.assertEqual(written['seven_day'], {'used_percentage': 7.0, 'resets_at': 1738857600})
        self.assertNotIn('five_hour', written)
        self.assertNotIn('provider_windows', written)

    def test_no_weekly_window_leaves_the_old_file_alone(self):
        self.usage.parent.mkdir(parents=True)
        self.usage.write_text('{"captured_at": 1}')
        for name in ('before-first-response.json', 'malformed-window.json'):
            result = self.collect((SAMPLES / name).read_text())
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, 'squad: no usage reading yet\n')
            self.assertEqual(self.usage.read_text(), '{"captured_at": 1}')

    def test_bad_input_never_fails_the_status_line(self):
        for text in ('', 'not json', '[]', '{"rate_limits": []}'):
            result = self.collect(text)
            self.assertEqual(result.returncode, 0, text)
            self.assertFalse(self.usage.exists(), text)

    def test_quiet_writes_and_prints_nothing(self):
        result = self.collect((SAMPLES / 'subscriber.json').read_text(), '--quiet')
        self.assertEqual(result.stdout, '')
        self.assertTrue(self.usage.exists())

    def test_unwritable_location_still_exits_zero(self):
        blocker = Path(self.tmp.name) / 'file'
        blocker.write_text('')
        self.env['SQUAD_USAGE_FILE'] = str(blocker / 'usage.json')
        result = self.collect((SAMPLES / 'subscriber.json').read_text())
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.startswith('squad: cannot write usage file'))

    def quota(self):
        return subprocess.run([sys.executable, str(QUOTA), '--json'], env=self.env,
                              capture_output=True, text=True, cwd=self.tmp.name)

    def test_quota_reads_what_the_collector_wrote(self):
        # Day 7 of the window (reset in 12 hours): the default allowance is the 85% cap.
        self.collect(self.sample('subscriber.json', {'seven_day': 12 * 3600, 'five_hour': 3600}))
        result = self.quota()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out['verdict'], 'run')
        self.assertEqual(out['weekly_used'], 41.2)
        self.assertEqual(out['data_age_min'], 0)

    def test_quota_suspends_on_a_full_five_hour_window(self):
        data = json.loads(self.sample('subscriber.json', {'seven_day': 12 * 3600, 'five_hour': 3600}))
        data['rate_limits']['five_hour']['used_percentage'] = 100
        self.collect(json.dumps(data))
        out = json.loads(self.quota().stdout)
        self.assertEqual((out['verdict'], out['reason']), ('suspend', 'provider-limit'))

    def test_quota_says_missing_before_any_reading(self):
        self.collect((SAMPLES / 'before-first-response.json').read_text())
        result = self.quota()
        self.assertEqual(result.returncode, 3)
        self.assertEqual(result.stdout.strip(), 'missing: no usage reading yet')


if __name__ == '__main__':
    unittest.main()
