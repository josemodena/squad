"""Board chat: harness errors always show, and a failed turn is in the work log.

The harness writes its own errors (not signed in, a usage or rate limit, an API
error, a prompt that is too long, low credit) as an assistant message, so they
reach the display hook like model text, and the turn then ends with StopFailure,
not Stop. The payloads below have the shape Claude Code sends for those events;
the texts are the harness's own wording. No model is called and no real session
is touched.
"""
import datetime as dt
import json
import subprocess
import time
import unittest

from test_board_chat import HOOKS, PLUGIN, ROOT
from test_board_hide_and_log import Board
from test_board_stop import StopFixture, WEDNESDAY

FAILURE = 'board-failure.sh'
LIB = PLUGIN/'scripts/lib/board.sh'
# Each prefix with a message the harness writes after it (illustrative endings).
MESSAGES = {
    'API Error': 'API Error: Request rejected (429) · This request would exceed your rate limit.',
    'Not logged in': 'Not logged in · Please run /login',
    'Invalid API key': 'Invalid API key · Fix external API key',
    'OAuth token': 'OAuth token has expired. Please run /login.',
    'Prompt is too long': 'Prompt is too long · reduce attached files or start with less context.',
    'Credit balance is too low': 'Credit balance is too low',
    'Request timed out': 'Request timed out.',
    "You've hit your": "You've hit your limit · resets 5pm",
    "You've reached your": "You've reached your usage limit for this week.",
    "You're out of usage": "You're out of usage for now.",
    'Claude AI usage limit': 'Claude AI usage limit reached|1767225600',
}


def library_prefixes():
    out = subprocess.run(['bash', '-c', '. "$1"; printf "%s" "$BOARD_HARNESS"', '_', str(LIB)],
                         text=True, capture_output=True, check=True)
    return out.stdout.split('|')


class TheHarnessMessages(Board):
    def harness_records(self):
        return [r for r in self.records('message') if r['gate'] == 'harness']

    def test_the_library_holds_the_list_in_one_place(self):
        self.assertEqual(library_prefixes(), list(MESSAGES))
        display = (HOOKS/'board-display.sh').read_text()
        for prefix in MESSAGES:
            self.assertNotIn(prefix, display, 'the list lives in lib/board.sh only')

    def test_each_harness_message_shows_and_is_logged_as_harness(self):
        for i, (prefix, text) in enumerate(MESSAGES.items()):
            with self.subTest(prefix=prefix):
                self.assertTrue(self.shown(self.batch(text, f'h{i}', pid=f'p{i}')), prefix)
                [record] = [r for r in self.harness_records() if r['pid'] == f'p{i}']
                self.assertEqual((record['visible'], record['label'], record['text']), (True, '', text))

    def test_it_shows_whatever_comes_after_the_prefix(self):
        # A model that imitates one only shows more: the safe side.
        self.assertTrue(self.shown(self.batch('API Error: anything at all, #123 and fix/retry-export.')))

    def test_leading_space_and_a_typographic_apostrophe_still_count(self):
        self.assertTrue(self.shown(self.batch('\n  Not logged in · Please run /login', 'a')))
        self.assertTrue(self.shown(self.batch('You\u2019ve hit your limit · resets 5pm', 'b')))
        self.assertEqual(len(self.harness_records()), 2)

    def test_a_prefix_inside_the_text_is_not_a_harness_message(self):
        self.assertTrue(self.hidden(self.batch('The export page now explains an API Error to users.')))
        self.assertTrue(self.hidden(self.batch('Checked: Not logged in users see the sign-in page.', 'b')))
        self.assertEqual(self.harness_records(), [])

    def test_a_blank_first_batch_leaves_it_to_the_next(self):
        self.assertTrue(self.hidden(self.batch('\n', 'h', 0, False)))
        # A blank held batch has nothing to show, so the batch shows as it is.
        self.assertTrue(self.shown(self.batch('API Error: 500 Internal server error.', 'h', 1, True)))
        [record] = self.harness_records()
        self.assertEqual((record['visible'], record['text']), (True, '\nAPI Error: 500 Internal server error.'))

    def test_a_prefix_split_across_batches_holds_the_decision(self):
        self.assertTrue(self.hidden(self.batch('API Err', 's', 0, False)))
        result = self.batch('or: 529 Overloaded.', 's', 1, False)
        self.assertEqual(json.loads(result.stdout)['hookSpecificOutput']['displayContent'],
                         'API Error: 529 Overloaded.')
        self.assertTrue(self.shown(self.batch(' Try again in a moment.', 's', 2, True)))
        self.assertTrue(self.hidden(self.batch('You', 'y', 0, False)))
        result = self.batch("'ve hit your limit", 'y', 1, True)
        self.assertEqual(json.loads(result.stdout)['hookSpecificOutput']['displayContent'],
                         "You've hit your limit")
        self.assertEqual({r['text'] for r in self.harness_records()},
                         {'API Error: 529 Overloaded. Try again in a moment.', "You've hit your limit"})

    def test_a_held_start_that_becomes_routine_text_is_hidden(self):
        self.assertTrue(self.hidden(self.batch('API', 'r', 0, False)))
        self.assertTrue(self.hidden(self.batch(' docs are updated.', 'r', 1, True)))
        self.assertEqual(self.harness_records(), [])

    def test_only_the_first_batch_decides(self):
        self.assertTrue(self.hidden(self.batch('Routine note.\n', 'n', 0, False)))
        self.assertTrue(self.hidden(self.batch('API Error: late text.', 'n', 1, True)))
        self.assertEqual(self.harness_records(), [])

    def test_a_harness_message_is_not_a_message_to_the_decider(self):
        # It shows, but it neither counts as the PM's reply nor resets the quiet limit.
        self.batch(MESSAGES['Not logged in'])
        self.assertFalse((self.state/'status'/'last-visible').exists())
        turn = self.turn()
        self.assertIn('harness=1', turn)
        self.assertFalse([line for line in turn if line.startswith('visible=')])

    def test_off_or_outside_a_board_session_nothing_changes(self):
        (self.state/'mode').write_text('off\n')
        result = self.batch(MESSAGES['API Error'])
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertEqual(self.records(), [])


class TheFailedTurn(Board):
    def fail(self, error='rate_limit', last=MESSAGES['API Error'], pid='p1', details=None, raw=None, **env):
        payload = {'session_id': 's1', 'transcript_path': '/dev/null', 'cwd': str(self.project),
                   'prompt_id': pid, 'effort': {'level': 'medium'}, 'hook_event_name': 'StopFailure',
                   'error': error, 'last_assistant_message': last}
        if details is not None:
            payload['error_details'] = details
        env.setdefault('SQUAD_BOARD_FAILURE_INLINE', '1')
        if raw is not None:
            return subprocess.run(['bash', str(HOOKS/FAILURE)], input=raw, text=True, capture_output=True,
                                  env=self.env(**env), cwd=self.project, timeout=60)
        return self.hook(FAILURE, payload, **env)

    def test_it_writes_the_record_after_the_harness_has_gone(self):
        # The harness stops a headless run's hooks as soon as the turn has failed,
        # so the hook hands the work to its own session and returns at once.
        self.prompt('How is the export going?')
        result = self.fail('rate_limit', SQUAD_BOARD_FAILURE_INLINE='')
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)
        deadline = time.monotonic() + 10
        while not self.records('failure') and time.monotonic() < deadline:
            time.sleep(0.05)
        [record] = self.records('failure')
        self.assertEqual((record['gate'], record['origin'], record['pid']), ('rate_limit', 'typed', 'p1'))

    def test_a_failed_turn_writes_one_failure_record(self):
        self.prompt('How is the export going?')
        self.batch(MESSAGES['API Error'])
        result = self.fail()
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)
        [record] = self.records('failure')
        self.assertEqual((record['gate'], record['origin'], record['pid'], record['sid'], record['visible']),
                         ('rate_limit', 'typed', 'p1', 's1', False))
        self.assertEqual(record['text'], MESSAGES['API Error'])

    def test_every_documented_error_kind_is_kept(self):
        kinds = ('rate_limit', 'authentication_failed', 'oauth_org_not_allowed', 'account_on_hold',
                 'billing_error', 'invalid_request', 'model_not_found', 'server_error',
                 'max_output_tokens', 'cloud_credential_error', 'unknown')
        for i, kind in enumerate(kinds):
            self.fail(kind, pid=f'k{i}')
        self.assertEqual([r['gate'] for r in self.records('failure')], list(kinds))

    def test_an_odd_or_missing_kind_is_unknown(self):
        self.fail('Rate Limit; rm -rf x', pid='a')
        self.fail(None, pid='b')
        self.assertEqual([r['gate'] for r in self.records('failure')], ['unknown', 'unknown'])

    def test_the_details_follow_the_message(self):
        self.fail('invalid_request', MESSAGES['Prompt is too long'],
                  details='400 prompt is too long: 250000 tokens > 200000 maximum')
        [record] = self.records('failure')
        self.assertEqual(record['text'], MESSAGES['Prompt is too long']
                         + '\n400 prompt is too long: 250000 tokens > 200000 maximum')

    def test_an_agent_turn_keeps_its_origin_and_the_turn_file_goes(self):
        self.prompt('<task-notification>\n<summary>Review passed</summary>')
        self.fail('server_error')
        [record] = self.records('failure')
        self.assertEqual(record['origin'], 'auto')
        self.assertFalse((self.state/'turn'/'p1').exists())

    def test_it_fails_safe(self):
        for raw in ('not json', '[]', ''):
            result = self.fail(raw=raw)
            self.assertEqual((result.returncode, result.stdout), (0, ''), raw)
        self.assertEqual(self.records('failure'), [])
        (self.state/'mode').write_text('off\n')
        self.assertEqual(self.fail().stdout, '')
        self.assertEqual(self.records(), [])
        result = self.fail(board=False)
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_squad_log_marks_a_shown_harness_message(self):
        self.batch(MESSAGES['Not logged in'])
        self.assertRegex(self.command('log').stdout,
                         r'\d\d:\d\d message typed shown \(harness\): Not logged in')

    def test_squad_log_says_the_turn_failed(self):
        self.fail('billing_error', MESSAGES['Credit balance is too low'])
        out = self.command('log').stdout
        self.assertRegex(out, r'\d\d:\d\d failure typed turn failed \(billing_error\): Credit balance is too low')

    def test_the_read_back_says_the_turn_failed(self):
        self.fail('authentication_failed', MESSAGES['Not logged in'])
        result = self.hook('board-session.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r'turn failed \(authentication_failed\): Not logged in')

    def test_the_hook_uses_shell_and_jq_only(self):
        self.assertNotRegex((HOOKS/FAILURE).read_text(), r'\bpython3?\b')

    def test_it_has_its_own_stop_failure_entry(self):
        hooks = json.loads((PLUGIN/'hooks/hooks.json').read_text())['hooks']
        groups = [g for g in hooks['StopFailure'] if any(FAILURE in h['command'] for h in g['hooks'])]
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]['hooks']), 1)
        self.assertIn(groups[0].get('matcher', '*'), ('*', ''), 'every error kind')
        self.assertNotIn('onFailure', groups[0]['hooks'][0])



class TheQuietLimitIgnoresHarnessMessages(StopFixture):
    def test_a_shown_harness_message_does_not_end_a_quiet_spell(self):
        self.config(status_time='off', quiet_days='2')
        yesterday = (WEDNESDAY - dt.timedelta(days=1)).replace(hour=11)
        error = self.rec(pid='err', visible=True, gate='harness', when=yesterday,
                         text=MESSAGES['API Error'])
        self.log(error, day=yesterday)
        for days in (3, 2):
            when = (WEDNESDAY - dt.timedelta(days=days)).replace(hour=11)
            self.log(self.prompt(pid=f'b{days}', when=when), day=when)
        self.log(self.prompt(pid='q1', when=WEDNESDAY), day=WEDNESDAY)
        self.turn_file('q1', 'origin=auto')
        reason = self.block(self.stop('Nothing new.', pid='q1', now=WEDNESDAY.replace(hour=12)))
        self.assertIn('STATUS', reason)


if __name__ == '__main__':
    unittest.main()
