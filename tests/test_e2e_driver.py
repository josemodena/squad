"""The two-sessions end-to-end driver's own logic: which checks run, the exit code, its settings.

The driver itself is opt-in and needs real zellij and Claude Code; these tests
import it and call its pure parts only. Nothing is started.
"""
import importlib
import os
from pathlib import Path
import sys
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
        self.assertEqual(names({'5'}), ['check_start', 'check_status_and_relay'])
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

    def test_stop_is_settled_when_status_shows_no_role_live(self):
        live = 'work: tab w, name p-work, live, idle, last turn none, relay nothing unacked, Remote Control off'
        dead = live.replace(', live,', ', dead,')
        self.assertEqual(self.d.still_live(live + '\n' + dead.replace('work:', 'management:')), ['work'])
        self.assertEqual(self.d.still_live(dead), [])


if __name__ == '__main__':
    unittest.main()
