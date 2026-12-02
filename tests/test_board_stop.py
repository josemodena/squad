"""Board chat, piece three: the Stop hook.

The hook closes each turn of a PM session with board chat on: it writes the
turn record, blocks at most once where hiding could lose something, leaves
notes on shown messages for the next turn, and asks for the end-of-day STATUS.

Turns are built by running the real prompt and display hooks, so the Stop hook
reads the turn file and the work log exactly as they write them. Only the
status tests, which need other days, write log records and turn lines by hand.
No model is called and no real session is touched.
"""
import datetime as dt
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import unittest

from test_board_chat import Fixture, HOOKS, LABELS, PLUGIN

STOP = 'board-stop.sh'
LIB = PLUGIN/'scripts/lib/board.sh'
NOTE = '<task-notification>\n<task-id>a1</task-id>\n<summary>Review passed</summary>'
# A Wednesday, well after the default status time, in the fixtures' UTC.
WEDNESDAY = dt.datetime(2026, 12, 2, 18, 0, tzinfo=dt.timezone.utc)
SHOWN_WARNING = 'WARNING: the export may miss Friday 4 December by two days.\nNeed from you: nothing.'


def epoch(when):
    return str(int(when.timestamp()))


class StopFixture(Fixture):
    def setUp(self):
        super().setUp()
        (self.state/'log').mkdir(parents=True)
        (self.state/'mode').write_text('on\n')
        self.config(status_time='off', quiet_days='0')
        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        self.count = 0

    def config(self, **values):
        base = {'status_time': '17:30', 'quiet_days': '2', 'log_days': '30',
                'wake_marker': 'Resume the session.'}
        base.update(values)
        (self.state/'config').write_text(''.join(f'{k}={v}\n' for k, v in base.items()))

    # --- the real hooks build the turn ---------------------------------------------
    def ask(self, text='How is the export going?', pid='turn-1'):
        payload = {'session_id': 'fixture', 'transcript_path': '/dev/null', 'cwd': str(self.project),
                   'prompt_id': pid, 'permission_mode': 'default',
                   'hook_event_name': 'UserPromptSubmit', 'prompt': text}
        result = self.hook('board-prompt.sh', payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def say(self, text, pid='turn-1'):
        self.count += 1
        payload = {'session_id': 'fixture', 'transcript_path': '/dev/null', 'cwd': str(self.project),
                   'prompt_id': pid, 'hook_event_name': 'MessageDisplay', 'turn_id': 't1',
                   'message_id': f'm{self.count}', 'index': 0, 'final': True, 'delta': text}
        result = self.hook('board-display.sh', payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def turn(self, pid='turn-1'):
        path = self.state/'turn'/pid
        return path.read_text().splitlines() if path.exists() else []

    # --- hand-made state, for other days -------------------------------------------
    def log(self, *records, day=None):
        day = day or self.now
        path = self.state/'log'/(day.strftime('%Y-%m-%d')+'.jsonl')
        with path.open('a') as f:
            for r in records:
                f.write(json.dumps(r)+'\n')
        return path

    def rec(self, kind='message', pid='turn-1', origin='auto', visible=False, label='',
            gate='', text='', when=None):
        when = when or self.now
        return {'v': 1, 'ts': when.strftime('%Y-%m-%dT%H:%M:%SZ'), 'sid': 'fixture', 'pid': pid,
                'kind': kind, 'origin': origin, 'visible': visible, 'label': label,
                'gate': gate, 'text': text}

    def prompt(self, text=NOTE, origin='auto', pid='turn-1', when=None):
        return self.rec('prompt', pid=pid, origin=origin, text=text, when=when)

    def shown(self, text, label, pid='turn-1', origin='auto', when=None):
        return self.rec(pid=pid, origin=origin, visible=True, label=label, text=text, when=when)

    def turn_file(self, pid, *lines):
        (self.state/'turn').mkdir(exist_ok=True)
        with (self.state/'turn'/pid).open('a') as f:
            f.write(''.join(line + '\n' for line in lines))

    # --- the Stop hook ------------------------------------------------------------
    def stop(self, last='', pid='turn-1', active=False, crons=(), now=None, raw=None, **env):
        payload = {'session_id': 'fixture', 'prompt_id': pid, 'hook_event_name': 'Stop',
                   'stop_hook_active': active, 'last_assistant_message': last,
                   'background_tasks': [], 'session_crons': list(crons)}
        if now is not None:
            env['SQUAD_BOARD_NOW'] = epoch(now)
        if raw is not None:
            return subprocess.run(['bash', str(HOOKS/STOP)], input=raw, text=True,
                                  capture_output=True, env=self.env(**env), cwd=self.project,
                                  timeout=60)
        return self.hook(STOP, payload, **env)

    def records(self, kind=None):
        out = []
        for path in sorted((self.state/'log').glob('*.jsonl')):
            for line in path.read_text().splitlines():
                r = json.loads(line)
                if kind is None or r['kind'] == kind:
                    out.append(r)
        return out

    def block(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.strip(), 'expected a block')
        out = json.loads(result.stdout)
        self.assertEqual(out['decision'], 'block')
        return out['reason']

    def no_block(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '', 'expected no block')

    def feedback(self):
        path = self.state/'feedback'
        return path.read_text() if path.exists() else ''


class TheGate(StopFixture):
    def test_a_session_without_board_state_is_untouched(self):
        self.ask()
        before = sorted(p.name for p in self.state.rglob('*'))
        result = self.stop('All done.', board=False)
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertEqual(sorted(p.name for p in self.state.rglob('*')), before)

    def test_mode_off_or_missing_does_nothing(self):
        self.ask()
        for mode in ('off\n', None):
            if mode is None:
                (self.state/'mode').unlink()
            else:
                (self.state/'mode').write_text(mode)
            result = self.stop('No label here.')
            self.assertEqual((result.returncode, result.stdout), (0, ''))
            self.assertEqual(self.records('turn'), [])

    def test_input_that_is_not_json_blocks_nothing(self):
        self.ask()
        result = self.stop(raw='{not json')
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_a_missing_library_blocks_nothing(self):
        self.ask()
        result = self.stop('Here is the answer.', CLAUDE_PLUGIN_ROOT=str(self.base/'nowhere'))
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_stop_hook_active_never_blocks(self):
        self.ask()
        self.say('Here is the answer.')
        self.no_block(self.stop('Here is the answer.', active=True))

    def test_when_the_block_cannot_be_marked_nothing_is_blocked(self):
        self.ask()
        self.say('Here is the answer.')
        turn = self.state/'turn'
        turn.chmod(stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(turn.chmod, stat.S_IRWXU)
        (turn/'turn-1').chmod(stat.S_IRUSR)
        self.addCleanup((turn/'turn-1').chmod, stat.S_IRUSR | stat.S_IWUSR)
        self.no_block(self.stop('Here is the answer.'))
        self.assertEqual(self.records('block'), [])

    def test_the_hook_uses_no_python(self):
        self.assertNotRegex((HOOKS/STOP).read_text(), r'\bpython3?\b')


class TheTurnRecord(StopFixture):
    def test_the_final_message_is_kept_when_the_display_hook_did_not_log_it(self):
        self.ask(NOTE)
        self.no_block(self.stop('Review passed; merging next.'))
        [turn] = self.records('turn')
        self.assertEqual(turn['pid'], 'turn-1')
        self.assertEqual(turn['origin'], 'auto')
        self.assertEqual(turn['text'], 'Review passed; merging next.')
        self.assertRegex(turn['ts'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        self.assertEqual(turn['v'], 1)

    def test_a_final_message_far_over_an_argument_s_size_is_still_recorded(self):
        self.ask(NOTE)
        self.no_block(self.stop('x' * 300_000))
        [turn] = self.records('turn')
        self.assertEqual(turn['text'], 'x' * 8000)

    def test_an_already_logged_final_message_is_not_repeated(self):
        self.ask('[wake] check the board')
        self.say('Review passed; merging next.\n')
        self.no_block(self.stop('Review passed; merging next.'))
        [turn] = self.records('turn')
        self.assertEqual(turn['text'], '')

    def test_a_turn_with_typed_and_agent_prompts_is_mixed(self):
        self.ask()
        self.ask(NOTE)
        self.say('ANSWER: Yes.\nNeed from you: nothing.')
        self.no_block(self.stop('ANSWER: Yes.\nNeed from you: nothing.'))
        self.assertEqual(self.records('turn')[0]['origin'], 'mixed')

    def test_the_turn_file_goes_at_a_stop_that_does_not_block(self):
        self.ask(NOTE)
        self.say('Review passed.')
        self.assertTrue(self.turn())
        self.no_block(self.stop('Review passed.'))
        self.assertFalse((self.state/'turn'/'turn-1').exists())

    def test_another_turn_does_not_count(self):
        self.ask(pid='turn-0')
        self.say('ANSWER: Earlier reply.\nNeed from you: nothing.', pid='turn-0')
        self.ask()
        reason = self.block(self.stop('Still looking.'))
        self.assertIn('ANSWER', reason)


class TheBlocks(StopFixture):
    def test_a_typed_prompt_with_nothing_shown_gets_one_answer(self):
        self.ask()
        self.say('Yes, Friday holds.')
        reason = self.block(self.stop('Yes, Friday holds.'))
        self.assertIn('ANSWER', reason)
        self.assertIn('ok', reason)
        self.assertIn('blocked=1', self.turn())
        [block] = self.records('block')
        self.assertEqual((block['pid'], block['gate'], block['text']), ('turn-1', 'unanswered', reason))

    def test_a_turn_without_a_prompt_record_counts_as_typed(self):
        reason = self.block(self.stop('Yes, Friday holds.'))
        self.assertIn('ANSWER', reason)

    def test_a_typed_prompt_with_a_shown_answer_does_not_block(self):
        self.ask()
        self.say('ANSWER: Yes, Friday holds.\nNeed from you: nothing.')
        self.no_block(self.stop('ANSWER: Yes, Friday holds.\nNeed from you: nothing.'))

    def test_it_blocks_at_most_once_per_turn(self):
        self.ask()
        self.say('Yes, Friday holds.')
        self.block(self.stop('Yes, Friday holds.'))
        self.no_block(self.stop('Yes, Friday holds.'))
        self.assertEqual(len(self.records('block')), 1)
        self.assertEqual(len(self.records('turn')), 2)
        self.assertFalse((self.state/'turn'/'turn-1').exists())

    def test_a_prompt_from_a_session_cron_is_not_the_decider(self):
        cron = {'id': 'c1', 'schedule': '*/30 * * * *', 'recurring': True,
                'prompt': 'check the board and carry on'}
        self.ask('check the board and carry on')
        self.say('Nothing new.')
        self.no_block(self.stop('Nothing new.', crons=[cron]))

    def test_a_clipped_cron_prompt_still_matches(self):
        long = 'check the board ' * 100
        cron = {'id': 'c1', 'schedule': '0 9 * * 1-5', 'recurring': True,
                'prompt': long[:1000] + '… [+600 chars]'}
        self.ask(long)
        self.no_block(self.stop('Nothing new.', crons=[cron]))

    def test_a_cron_that_does_not_match_still_blocks(self):
        cron = {'id': 'c1', 'schedule': '0 9 * * 1-5', 'recurring': True, 'prompt': 'something else'}
        self.ask()
        self.block(self.stop('Yes, Friday holds.', crons=[cron]))

    def test_an_agent_turn_whose_hidden_note_names_an_exception_cue(self):
        self.ask(NOTE)
        self.say('The export is now at risk for Friday.')
        reason = self.block(self.stop('The export is now at risk for Friday.'))
        self.assertIn("'at risk'", reason)
        self.assertIn('questions 1 to 4', reason)
        self.assertIn('ok', reason)
        self.assertEqual(self.records('block')[0]['gate'], 'cue')

    def test_the_cue_is_read_from_the_hidden_final_message(self):
        self.ask(NOTE)
        self.say('The export is now at risk for Friday.')
        self.block(self.stop(''))

    def test_a_demoted_done_that_names_a_cue_is_asked_to_be_rewritten(self):
        self.ask(NOTE)
        self.say('DONE: Merged the export.\nNeed from you: nothing.')
        reason = self.block(self.stop('DONE: Merged the export.\nNeed from you: nothing.'))
        self.assertIn('users can now do', reason)

    def test_an_agent_turn_with_a_routine_note_does_not_block(self):
        self.ask(NOTE)
        self.say('Review passed; merging next.')
        self.no_block(self.stop('Review passed; merging next.'))

    def test_a_cue_in_a_turn_that_showed_something_does_not_block(self):
        self.ask(NOTE)
        self.say(SHOWN_WARNING)
        self.say('Logged: the export is at risk.')
        self.no_block(self.stop('Logged: the export is at risk.'))

    def test_a_demoted_decision_is_sent_again(self):
        text = 'DECISION by 4 December: ship #123 now or wait?'
        self.ask(NOTE)
        self.say(text)
        self.assertIn('demoted=DECISION:identifier', self.turn())
        reason = self.block(self.stop(text))
        self.assertIn('DECISION', reason)
        self.assertIn('internal reference', reason)
        self.assertIn('hidden', reason)

    def test_a_demoted_decision_after_a_shown_one_is_sent_again(self):
        # Only a DECISION shown after the demotion counts as sending it again.
        self.ask('go')
        self.say('DECISION by 4 December: ship the export now? Need from you: yes or no.')
        self.say('DECISION by 5 December: drop #123 from scope? Need from you: yes or no.')
        turn = self.turn()
        self.assertLess(turn.index('visible=DECISION'), turn.index('demoted=DECISION:identifier'))
        reason = self.block(self.stop('DECISION by 5 December: drop #123 from scope?'))
        self.assertIn('DECISION', reason)
        self.assertIn('internal reference', reason)

    def test_a_decision_whose_label_was_split_across_batches_is_sent_again(self):
        # The display hook holds the split label, so the Stop hook sees the demotion.
        self.ask(NOTE)
        for index, delta in enumerate(['DEC', 'ISION by 4 December: ship #123 now?']):
            payload = {'session_id': 'fixture', 'prompt_id': 'turn-1', 'hook_event_name': 'MessageDisplay',
                       'message_id': 'split', 'index': index, 'final': index == 1, 'delta': delta}
            self.assertEqual(self.hook('board-display.sh', payload).returncode, 0)
        reason = self.block(self.stop('DECISION by 4 December: ship #123 now?'))
        self.assertIn('DECISION', reason)
        self.assertIn('internal reference', reason)

    def test_a_demotion_for_a_work_verb_says_so(self):
        text = 'ANSWER: Merged the draft; it is in.'
        self.ask()
        self.say(text)
        reason = self.block(self.stop(text))
        self.assertIn('ANSWER', reason)
        self.assertIn('work verb', reason)
        self.assertNotIn('saw no reply', reason)

    def test_a_demotion_already_resent_in_the_turn_does_not_block(self):
        self.ask(NOTE)
        self.say('DECISION by 4 December: ship #123 now or wait?')
        resent = ('DECISION by 4 December: ship the export now or wait a week?\n'
                  'If I hear nothing by 4 December, I will ship.')
        self.say(resent)
        self.no_block(self.stop(resent))

    def test_a_demoted_done_is_rewritten_even_after_a_shown_answer(self):
        self.ask()
        self.say('DONE: Merged the export piece.')
        self.say('ANSWER: Yes, Friday holds.\nNeed from you: nothing.')
        reason = self.block(self.stop('ANSWER: Yes, Friday holds.\nNeed from you: nothing.'))
        self.assertIn('users can now do', reason)
        self.assertIn('ok', reason)
        self.assertEqual(self.records('block')[0]['gate'], 'rewrite')

    def test_a_warning_that_fails_a_check_is_shown_and_never_blocks(self):
        text = 'WARNING: the export in #123 may miss Friday 4 December.\nNeed from you: nothing.'
        self.ask(NOTE)
        self.assertEqual(self.say(text).stdout, '')
        self.assertIn('flagged=WARNING:identifier', self.turn())
        self.no_block(self.stop(text))
        notes = self.feedback()
        self.assertIn('WARNING', notes)
        self.assertIn('internal reference', notes)
        [record] = self.records('feedback')
        self.assertIn('WARNING', record['text'])

    def test_a_flagged_warning_gets_one_note_about_its_reference(self):
        text = 'WARNING: the export in #123 may miss Friday 4 December.\nNeed from you: nothing.'
        self.ask(NOTE)
        self.say(text)
        self.no_block(self.stop(text))
        lines = [line for line in self.feedback().splitlines() if line.startswith('- ')]
        self.assertEqual([line for line in lines if 'internal reference' in line],
                         [lines[0]], lines)

    def test_a_flagged_warning_is_noted_once_across_a_block(self):
        self.ask()
        self.say('WARNING: Merged late, so Friday 4 December may slip.\nNeed from you: nothing.')
        self.say('DONE: Merged the export piece.')
        self.block(self.stop('DONE: Merged the export piece.'))
        self.say('Nothing is left once the work verb is gone.')
        self.no_block(self.stop('ok', active=True))
        self.assertEqual(self.feedback().count('Your WARNING message was shown'), 1)

    def test_no_reason_asks_for_a_report_of_a_mistake(self):
        # The PM fixes its own mistakes silently; a hook never asks it to own up.
        turns = [(None, 'Yes.'), (NOTE, 'DECISION by 4 December: ship #123?'),
                 (NOTE, 'DONE: Merged it.'), (NOTE, 'This is at risk.'),
                 ('Is it ready?', 'ANSWER: Merged it.')]
        reasons = []
        for i, (prompt, text) in enumerate(turns):
            pid = f'turn-{i}'
            if prompt:
                self.ask(prompt, pid=pid)
            self.say(text, pid=pid)
            reasons.append(self.block(self.stop(text, pid=pid)))
        for reason in reasons:
            self.assertNotRegex(reason, r'(?i)\b(report|mistake|error|apolog|admit|confess)')
            self.assertNotRegex(reason, r'/home/')
            for word in re.findall(r'\b[A-Z]{2,}\b', reason):
                self.assertIn(word, LABELS, reason)


class TheStatus(StopFixture):
    def setUp(self):
        super().setUp()
        self.config(status_time='17:30', quiet_days='0')

    def day(self, when):
        return when.strftime('%Y-%m-%d')

    def active_day(self, when, pid='p-earlier'):
        self.log(self.prompt(pid=pid, when=when.replace(hour=10)),
                 self.rec(pid=pid, text='Review passed.', when=when.replace(hour=10)), day=when)

    def stop_auto(self, now, pid, last='Nothing new.'):
        self.log(self.prompt(pid=pid, when=now), day=now)
        self.turn_file(pid, 'origin=auto')
        return self.stop(last, pid=pid, now=now)

    def test_after_the_time_on_an_active_day_it_is_asked_once(self):
        self.active_day(WEDNESDAY)
        reason = self.block(self.stop_auto(WEDNESDAY, 'w1'))
        self.assertIn('STATUS', reason)
        self.assertIn('STATUS form', reason)
        self.assertIn(str(self.state/'log'), reason)
        self.assertTrue((self.state/'status'/('asked-'+self.day(WEDNESDAY))).exists())
        self.assertEqual(self.records('block')[0]['gate'], 'status')
        self.no_block(self.stop_auto(WEDNESDAY + dt.timedelta(minutes=30), 'w2'))

    def test_the_records_it_writes_carry_the_hook_s_day(self):
        self.active_day(WEDNESDAY)
        self.block(self.stop_auto(WEDNESDAY, 'w1'))
        [turn] = self.records('turn')
        self.assertEqual(turn['ts'], '2026-12-02T18:00:00Z')
        self.assertTrue((self.state/'log'/'2026-12-02.jsonl').exists())

    def test_before_the_time_it_is_not_asked_for_today(self):
        self.active_day(WEDNESDAY)
        self.active_day(WEDNESDAY - dt.timedelta(days=1))
        (self.state/'status').mkdir()
        (self.state/'status'/('asked-'+self.day(WEDNESDAY - dt.timedelta(days=1)))).write_text('')
        self.no_block(self.stop_auto(WEDNESDAY.replace(hour=12), 'w1'))

    def test_a_shown_status_after_the_time_settles_it(self):
        self.active_day(WEDNESDAY)
        self.log(self.shown('STATUS 2 December: the export is on track for Friday 4 December.\n'
                            'Need from you: nothing.', 'STATUS', pid='w0',
                            when=WEDNESDAY.replace(hour=17, minute=45)), day=WEDNESDAY)
        self.no_block(self.stop_auto(WEDNESDAY, 'w1'))

    def test_a_status_shown_earlier_the_same_day_settles_it(self):
        self.active_day(WEDNESDAY)
        self.log(self.shown('STATUS 2 December: the export is on track for Friday 4 December.\n'
                            'Need from you: nothing.', 'STATUS', pid='w0',
                            when=WEDNESDAY.replace(hour=15)), day=WEDNESDAY)
        self.no_block(self.stop_auto(WEDNESDAY, 'w1'))
        self.assertFalse((self.state/'status'/('asked-'+self.day(WEDNESDAY))).exists())

    def test_not_on_a_weekend(self):
        saturday = WEDNESDAY + dt.timedelta(days=3)
        self.active_day(saturday)
        self.active_day(WEDNESDAY + dt.timedelta(days=2))
        self.no_block(self.stop_auto(saturday, 's1'))

    def test_not_on_a_day_without_activity(self):
        # The turn itself is a wake; a day with nothing else in its log is idle.
        self.no_block(self.stop_auto(WEDNESDAY, 'w1', last='ok'))

    def test_a_missed_friday_is_asked_on_monday_morning(self):
        friday = WEDNESDAY + dt.timedelta(days=2)
        monday = (WEDNESDAY + dt.timedelta(days=5)).replace(hour=9)
        self.active_day(friday)
        reason = self.block(self.stop_auto(monday, 'm1'))
        self.assertIn('STATUS', reason)
        self.assertIn('4 December', reason)
        self.assertIn(self.day(friday), reason)
        self.assertTrue((self.state/'status'/('asked-'+self.day(friday))).exists())

    def test_status_time_off_turns_it_off(self):
        self.config(status_time='off', quiet_days='0')
        self.active_day(WEDNESDAY)
        self.no_block(self.stop_auto(WEDNESDAY, 'w1'))

    def test_another_block_comes_first(self):
        self.active_day(WEDNESDAY)
        self.log(self.prompt('Is Friday still on?', origin='typed', pid='w1', when=WEDNESDAY), day=WEDNESDAY)
        self.turn_file('w1', 'origin=typed')
        reason = self.block(self.stop('Yes, Friday holds.', pid='w1', now=WEDNESDAY))
        self.assertIn('saw no reply', reason)
        self.assertFalse((self.state/'status'/('asked-'+self.day(WEDNESDAY))).exists())


class TheQuietLimit(StopFixture):
    def setUp(self):
        super().setUp()
        self.config(status_time='off', quiet_days='2')

    def busy(self, *days):
        for when in days:
            self.log(self.prompt(pid='b-'+when.strftime('%d'), when=when), day=when)

    def stop_auto(self, now, pid='q1'):
        self.log(self.prompt(pid=pid, when=now), day=now)
        self.turn_file(pid, 'origin=auto')
        return self.stop('Nothing new.', pid=pid, now=now)

    def test_working_days_without_a_shown_message_ask_for_a_line(self):
        monday = (WEDNESDAY - dt.timedelta(days=2)).replace(hour=11)
        last_week = monday - dt.timedelta(days=5)
        self.log(self.shown('STATUS: on track.', 'STATUS', pid='old', when=last_week), day=last_week)
        self.busy(monday, WEDNESDAY - dt.timedelta(days=1))
        now = WEDNESDAY.replace(hour=12)
        reason = self.block(self.stop_auto(now))
        self.assertIn('STATUS', reason)
        self.assertIn('on track', reason)
        self.assertTrue((self.state/'status'/('asked-'+now.strftime('%Y-%m-%d'))).exists())

    def test_a_recent_shown_message_keeps_it_quiet(self):
        yesterday = (WEDNESDAY - dt.timedelta(days=1)).replace(hour=11)
        self.log(self.shown('DONE: users can export.\nNeed from you: nothing.', 'DONE', pid='old',
                            when=yesterday), day=yesterday)
        self.busy(yesterday - dt.timedelta(days=3))
        self.no_block(self.stop_auto(WEDNESDAY.replace(hour=12)))

    def test_a_log_younger_than_the_limit_is_not_quiet_yet(self):
        self.no_block(self.stop_auto(WEDNESDAY.replace(hour=12)))


class TheNotes(StopFixture):
    def test_a_clean_answer_leaves_no_note(self):
        text = 'ANSWER: Yes, Friday 4 December holds.\nNeed from you: nothing.'
        self.ask()
        self.say(text)
        self.no_block(self.stop(text))
        self.assertEqual(self.feedback(), '')
        self.assertEqual(self.records('feedback'), [])

    def test_a_long_shown_done_gets_notes_not_a_block(self):
        first = 'DONE: ' + ' '.join(['word']*30) + '.'
        body = ' '.join(['more']*100) + ' See #123 for the detail.'
        # The reference sits past the first three lines, so the message shows.
        text = first + '\nMore.\nMore.\n' + body + '\nNeed from you: nothing.'
        self.ask(NOTE)
        self.say(text)
        self.no_block(self.stop(text))
        notes = self.feedback()
        self.assertIn('DONE', notes)
        self.assertIn('25 words', notes)
        self.assertIn('120 words', notes)
        self.assertIn('"#123"', notes)
        [record] = self.records('feedback')
        self.assertEqual(record['pid'], 'turn-1')
        self.assertIn('#123', record['text'])

    def test_a_decision_without_the_ask_and_effort_without_a_budget(self):
        text = ('DECISION by 4 December: ship the export now or wait a week?\n'
                'It took six hours and three agents so far.')
        self.ask(NOTE)
        self.say(text)
        self.no_block(self.stop(text))
        notes = self.feedback()
        self.assertIn('Need from you', notes)
        self.assertIn('budget', notes)

    def test_an_activity_verb_later_in_the_message(self):
        text = 'DONE: users can now export their reports.\nMerged the last change today.\nNeed from you: nothing.'
        self.ask(NOTE)
        self.say(text)
        self.stop(text)
        self.assertIn('"Merged"', self.feedback())

    def test_a_duplicate_and_a_second_done_on_the_same_day(self):
        text = 'DONE: users can now export their reports.\nNeed from you: nothing.'
        self.ask(NOTE, pid='turn-0')
        self.say(text, pid='turn-0')
        self.stop(text, pid='turn-0')
        self.ask(NOTE)
        self.say(text)
        self.no_block(self.stop(text))
        notes = self.feedback()
        self.assertIn('already shown', notes)
        self.assertIn('second DONE or STATUS', notes)

    def test_notes_are_not_repeated_on_the_turns_next_stop(self):
        text = 'DECISION by 4 December: ship the export now or wait a week?'
        self.ask(NOTE)
        self.say(text)
        self.stop(text)
        self.stop('ok', active=True)
        self.assertEqual(len(self.records('feedback')), 1)
        self.assertEqual(self.feedback().count('Need from you'), 1)

    def test_notes_never_ask_for_a_report_and_name_only_labels(self):
        text = ('WARNING: ' + ' '.join(['word']*30) + '. Merged in #123.\n'
                'It took six hours.')
        self.ask(NOTE)
        self.say(text)
        self.stop(text)
        notes = self.feedback()
        self.assertTrue(notes)
        self.assertNotRegex(notes, r'(?i)\b(report|mistake|error|apolog|admit|confess)')
        self.assertIn('silently', notes)
        quoted = re.sub(r'"[^"]*"', '', notes)
        for word in re.findall(r'\b[A-Z]{2,}\b', quoted):
            self.assertIn(word, LABELS, notes)


class TheHandOver(StopFixture):
    """Stop writes the notes; the next prompt hands them to Claude once."""

    def context(self, result):
        return json.loads(result.stdout)['hookSpecificOutput']['additionalContext'] if result.stdout else ''

    def test_the_next_prompt_delivers_the_notes_once_and_removes_them(self):
        text = 'DECISION by 4 December: ship the export now or wait a week?'
        self.ask(NOTE)
        self.say(text)
        self.no_block(self.stop(text))
        notes = self.feedback()
        self.assertIn('Need from you', notes)
        given = self.context(self.ask('Any news?', pid='turn-2'))
        self.assertEqual(given.strip(), notes.strip())
        self.assertFalse((self.state/'feedback').exists())
        self.assertEqual(self.context(self.ask('And now?', pid='turn-3')), '')

    def test_a_flagged_warning_reaches_the_next_turn(self):
        text = 'WARNING: Merged late, so Friday 4 December may slip.\nNeed from you: nothing.'
        self.ask(NOTE)
        self.say(text)
        self.no_block(self.stop(text))
        given = self.context(self.ask('Any news?', pid='turn-2'))
        self.assertIn('Your WARNING message was shown', given)
        self.assertIn('work verb', given)


class TheLibrary(unittest.TestCase):
    """The helpers this hook added to lib/board.sh."""

    def jq(self, program, text):
        script = f'. "{LIB}"; jq -c -n --arg t "$1" "$BOARD_JQ"\'$t | {program}\''
        result = subprocess.run(['bash', '-c', script, 'board', text], text=True, capture_output=True,
                                timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_refs_finds_every_internal_reference_whole(self):
        text = ('DONE: see docs/guides/export.md, #1234, a1b2c3d, PR 12 and fix/retry-export.\n'
                'Our #1 priority, fix/workaround and https://example.org/a/b.md are fine.')
        self.assertEqual(self.jq('board_refs', text),
                         ['#1234', 'PR 12', 'a1b2c3d', 'docs/guides/export.md', 'fix/retry-export'])

    def test_verbs_finds_work_verbs_that_open_a_sentence_or_an_item(self):
        text = 'DONE: users can export.\nMerged the change. Then we ran it.\n- fixed the totals'
        self.assertEqual(self.jq('board_verbs', text), ['Merged', 'fixed'])

    def test_the_gate_still_agrees_with_refs(self):
        for text in ('DONE: the export from #123 works.', 'DONE: see docs/guides/export.md.',
                     'STATUS: feat/export-csv is on track.'):
            self.assertEqual(self.jq('board_gate("DONE")', text), 'identifier', text)
            self.assertTrue(self.jq('board_refs', text), text)


class TheDirtyTree(StopFixture):
    def setUp(self):
        super().setUp()
        git = lambda *a: subprocess.run(['git', *a], cwd=self.project, check=True,
                                        capture_output=True)
        git('init', '-q')
        (self.project/'notes.txt').write_text('unsaved\n')

    def run_dirty(self, **env):
        return subprocess.run(['bash', str(HOOKS/'stop-dirty-tree.sh')], input='{}', text=True,
                              capture_output=True, env=self.env(**env), cwd=self.project, timeout=60)

    def test_without_board_chat_the_person_sees_the_warning(self):
        result = self.run_dirty(board=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('unsaved', json.loads(result.stdout)['systemMessage'])
        self.assertEqual(self.feedback(), '')

    def test_with_board_chat_the_warning_goes_to_the_model(self):
        result = self.run_dirty()
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertIn('unsaved', self.feedback())

    def test_with_the_mode_off_the_person_sees_it_again(self):
        (self.state/'mode').write_text('off\n')
        result = self.run_dirty()
        self.assertIn('systemMessage', json.loads(result.stdout))


class TheConfiguration(unittest.TestCase):
    def test_the_stop_hook_has_its_own_entry_without_a_matcher(self):
        hooks = json.loads((PLUGIN/'hooks/hooks.json').read_text())['hooks']
        groups = [g for g in hooks['Stop'] if any(STOP in h['command'] for h in g['hooks'])]
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]['hooks']), 1)
        self.assertNotIn('matcher', groups[0])
        self.assertLessEqual(groups[0]['hooks'][0]['timeout'], 10)
        self.assertNotIn('onFailure', groups[0]['hooks'][0])
        others = [h['command'] for g in hooks['Stop'] for h in g['hooks'] if STOP not in h['command']]
        self.assertTrue(any('stop-dirty-tree.sh' in c for c in others))
        self.assertTrue(any('activity.sh' in c for c in others))


if __name__ == '__main__':
    unittest.main()
