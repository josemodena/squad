"""Board chat, piece two: hide unlabelled text and write the work log.

The display and prompt hooks run as the harness runs them: bash, the recorded
hook input on standard input, against a temporary state directory. No model is
called and no real project or session is touched.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
import unittest

from test_board_chat import Fixture, HOOKS, PLUGIN, ROOT, LABELS

HIDE = {'hookSpecificOutput': {'hookEventName': 'MessageDisplay', 'displayContent': ''}}
TS = re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
WAKE = 'Squad conductor, automatic wake-up.'


class Board(Fixture):
    """A PM session whose board state is on, as board-session.sh leaves it."""

    def setUp(self):
        super().setUp()
        self.state.mkdir(parents=True)
        (self.state/'mode').write_text('on\n')
        (self.state/'config').write_text(
            f'status_time=17:30\nquiet_days=2\nlog_days=30\nwake_marker={WAKE}\n')
        self.count = 0

    def batch(self, delta, mid='m1', index=0, final=True, pid='p1', **env):
        payload = {'session_id': 's1', 'transcript_path': '/dev/null', 'cwd': str(self.project),
                   'prompt_id': pid, 'hook_event_name': 'MessageDisplay', 'turn_id': 't1',
                   'message_id': mid, 'index': index, 'final': final, 'delta': delta}
        if pid is None:
            del payload['prompt_id']
        return self.hook('board-display.sh', payload, **env)

    def message(self, text, mid=None, pid='p1'):
        self.count += 1
        result = self.batch(text, mid or f'm{self.count}', pid=pid)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def prompt(self, text, pid='p1', **env):
        payload = {'session_id': 's1', 'transcript_path': '/dev/null', 'cwd': str(self.project),
                   'prompt_id': pid, 'permission_mode': 'default',
                   'hook_event_name': 'UserPromptSubmit', 'prompt': text}
        result = self.hook('board-prompt.sh', payload, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def records(self, kind=None):
        out = []
        for path in sorted((self.state/'log').glob('*.jsonl')):
            for line in path.read_text().splitlines():
                record = json.loads(line)
                if kind is None or record['kind'] == kind:
                    out.append(record)
        return out

    def turn(self, pid='p1'):
        path = self.state/'turn'/pid
        return path.read_text().splitlines() if path.exists() else []

    def hidden(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip() != '' and json.loads(result.stdout) == HIDE

    def shown(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout == ''


class DisplayGate(Board):
    def test_no_board_state_prints_and_writes_nothing(self):
        result = self.batch('Routine note.', board=False)
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), ['config', 'mode'])

    def test_mode_off_prints_and_writes_nothing(self):
        (self.state/'mode').write_text('off\n')
        self.assertTrue(self.shown(self.batch('Routine note.')))
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), ['config', 'mode'])

    def test_no_mode_file_shows_everything(self):
        (self.state/'mode').unlink()
        self.assertTrue(self.shown(self.batch('Routine note.')))
        self.assertFalse((self.state/'log').exists())


class Labels(Board):
    def test_each_label_shows(self):
        for label in LABELS:
            self.assertTrue(self.shown(self.message(f'{label}: users can now export.\nNeed from you: nothing.')),
                            label)
        shown = [r['label'] for r in self.records('message') if r['visible']]
        self.assertEqual(shown, list(LABELS))

    def test_bold_heading_and_leading_blank_line_still_count(self):
        for text in ('**DONE**: users can now export.', '# STATUS 2 December: on track.',
                     '## WARNING: the date may slip.', '\n\nANSWER: yes.', '  DECISION by 4 December: which?'):
            self.assertTrue(self.shown(self.message(text)), text)

    def test_lower_case_and_unlabelled_text_hide(self):
        for text in ('Done. All green.', 'Review passed on the export piece; merging next.',
                     'DONEWITH this', 'I think DONE: no.'):
            self.assertTrue(self.hidden(self.message(text)), text)
        self.assertEqual([r['visible'] for r in self.records('message')], [False]*4)
        self.assertEqual({r['label'] for r in self.records('message')}, {''})


class HardGates(Board):
    def demoted(self, text, gate):
        result = self.message(text)
        self.assertTrue(self.hidden(result), text)
        record = self.records('message')[-1]
        self.assertEqual((record['visible'], record['gate']), (False, gate), text)
        return record

    def test_internal_identifiers_demote(self):
        for text in ('DONE: the export from #123 works.', 'STATUS: PR 12 may slip.',
                     'DONE: shipped at a1b2c3d.', 'STATUS: feat/export-csv is on track.',
                     'DECISION: keep src/export.py?', 'ANSWER: yes.\nSee fix/retry-export.\n',
                     'STATUS: issue #4567 is open.', 'DONE: see docs/guides/export.md for more.'):
            self.demoted(text, 'identifier')

    def test_activity_verbs_after_the_label_demote(self):
        for text in ('DONE: Merged the export.', 'STATUS 2 December: Ran the suite.',
                     '**DONE**: Finished the review.', 'DECISION by 4 December: Dispatched two agents.',
                     'DONE Reviewed everything.'):
            self.demoted(text, 'activity')

    def test_a_dash_full_stop_or_comma_before_any_case_of_the_verb_demotes(self):
        for text in ('DONE \u2014 Merged the export.', 'DONE - Merged the export.',
                     'DONE \u2013 Merged the export.', 'DONE. Finished the reconciliation.',
                     'DONE, merged the two forms.', 'DONE: shipped the new form.',
                     'DONE: Fixed the totals.', 'STATUS: deployed to staging.',
                     'DONE: Closed the loop on invoices.'):
            self.demoted(text, 'activity')

    def test_a_demotion_is_noted_in_the_turn(self):
        record = self.demoted('DONE: PR 12 is in.', 'identifier')
        self.assertEqual(record['label'], 'DONE')
        self.assertIn('demoted=DONE:identifier', self.turn())

    def test_a_warning_always_shows_and_records_the_failed_check(self):
        for text, gate in (('WARNING: PR 12 may slip.', 'identifier'),
                           ('WARNING: Started late; the bank feed will miss Friday.', 'activity')):
            self.assertTrue(self.shown(self.message(text)), text)
            record = self.records('message')[-1]
            self.assertEqual((record['visible'], record['label'], record['gate']), (True, 'WARNING', gate), text)
            self.assertIn(f'flagged=WARNING:{gate}', self.turn())
        self.assertFalse([line for line in self.turn() if line.startswith('demoted=')])
        self.assertEqual(self.turn().count('visible=WARNING'), 2)

    def test_ordinary_words_numbers_and_one_link_do_not_demote(self):
        for text in ('DONE: users can now export 2026 invoices; 1234567 rows, deadbeef style.',
                     'DONE: users can now export.\nWhy it matters: fewer emails.\nhttps://example.com/docs/export.html',
                     'STATUS 2 December: on track. Merged work is not the opening.'):
            self.assertTrue(self.shown(self.message(text)), text)

    def test_short_ordinals_word_pairs_and_bare_links_do_not_demote(self):
        for text in ('DONE: our #1 priority is live.', 'DONE: step #2 of the form is simpler.',
                     'DONE: the #10 most asked question now has an answer.',
                     'DONE: a quick fix/workaround is live.', 'DONE: the feat/benefit table is clearer.',
                     'DONE: pricing is at example.com/pricing.html',
                     'DONE: the guide is at www.example.org/help/export.html for users.'):
            self.assertTrue(self.shown(self.message(text)), text)
            self.assertEqual(self.records('message')[-1]['gate'], '', text)

    def test_only_the_first_three_lines_are_checked(self):
        self.assertTrue(self.shown(self.message('DONE: users can now export.\nOne.\nTwo.\nSee #123.')))


class Streaming(Board):
    def test_later_batches_follow_the_first_verdict(self):
        self.assertTrue(self.shown(self.batch('DONE: users can now export.\n', 'a', 0, False)))
        self.assertTrue(self.shown(self.batch('Details from #12.\n', 'a', 1, False)))
        self.assertTrue(self.hidden(self.batch('Routine note.\n', 'b', 0, False)))
        self.assertTrue(self.hidden(self.batch('DONE: looks like a label.\n', 'b', 1, False)))
        self.assertTrue(self.hidden(self.batch('', 'b', 2, True)))
        self.assertTrue(self.shown(self.batch('Last line', 'a', 2, True)))
        records = {r['text']: r for r in self.records('message')}
        self.assertEqual(len(records), 2)
        self.assertTrue(records['DONE: users can now export.\nDetails from #12.\nLast line']['visible'])
        self.assertFalse(records['Routine note.\nDONE: looks like a label.\n']['visible'])
        self.assertEqual(list((self.state/'msg').iterdir()), [])

    def test_a_blank_first_batch_leaves_the_decision_to_the_next(self):
        self.assertTrue(self.hidden(self.batch('\n', 'b1', 0, False, pid='p2')))
        self.assertTrue(self.shown(self.batch('DONE: users can export.\n', 'b1', 1, True, pid='p2')))
        self.assertTrue(self.hidden(self.batch('  \n', 'b2', 0, False)))
        self.assertTrue(self.hidden(self.batch('\n', 'b2', 1, False)))
        self.assertTrue(self.hidden(self.batch('Routine note.\n', 'b2', 2, False)))
        self.assertTrue(self.hidden(self.batch('DONE: looks like a label.\n', 'b2', 3, True)))
        records = {r['text']: r for r in self.records('message')}
        self.assertTrue(records['\nDONE: users can export.\n']['visible'])
        self.assertEqual(records['\nDONE: users can export.\n']['label'], 'DONE')
        self.assertFalse(records['  \n\nRoutine note.\nDONE: looks like a label.\n']['visible'])

    def test_a_label_split_across_batches_holds_the_decision(self):
        # The held text is shown with the batch that decides, so nothing is lost.
        self.assertTrue(self.hidden(self.batch('DEC', 's1', 0, False)))
        result = self.batch('ISION by 4 December: ship the export now?\n', 's1', 1, False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['hookSpecificOutput']['displayContent'],
                         'DECISION by 4 December: ship the export now?\n')
        self.assertTrue(self.shown(self.batch('Need from you: yes or no.', 's1', 2, True)))
        self.assertTrue(self.hidden(self.batch('\n**WA', 's2', 0, False)))
        self.assertTrue(self.hidden(self.batch('RN', 's2', 1, False)))
        result = self.batch('ING**: Friday may slip.', 's2', 2, True)
        self.assertEqual(json.loads(result.stdout)['hookSpecificOutput']['displayContent'],
                         '\n**WARNING**: Friday may slip.')
        records = {r['text']: r for r in self.records('message')}
        record = records['DECISION by 4 December: ship the export now?\nNeed from you: yes or no.']
        self.assertTrue(record['visible'])
        self.assertEqual(record['label'], 'DECISION')
        self.assertEqual(records['\n**WARNING**: Friday may slip.']['label'], 'WARNING')
        self.assertEqual(self.turn().count('visible=DECISION'), 1)
        self.assertIn('visible=WARNING', self.turn())

    def test_a_split_label_that_fails_a_check_is_demoted(self):
        self.assertTrue(self.hidden(self.batch('DEC', 'd1', 0, False)))
        self.assertTrue(self.hidden(self.batch('ISION by 4 December: ship #123 now?', 'd1', 1, True)))
        self.assertIn('demoted=DECISION:identifier', self.turn())
        [record] = self.records('message')
        self.assertEqual((record['label'], record['gate'], record['visible']),
                         ('DECISION', 'identifier', False))

    def test_a_prefix_with_more_text_after_it_decides_at_once(self):
        self.assertTrue(self.hidden(self.batch('DEC is short for December.', 'x1', 0, False)))
        self.assertTrue(self.hidden(self.batch('DONE: users can export.', 'x1', 1, True)))
        self.assertTrue(self.hidden(self.batch('DO', 'x2', 0, True)))
        records = {r['text']: r for r in self.records('message')}
        self.assertFalse(records['DEC is short for December.DONE: users can export.']['visible'])
        self.assertFalse(records['DO']['visible'])
        self.assertEqual(records['DO']['label'], '')

    def test_a_missing_verdict_shows_the_rest(self):
        self.assertTrue(self.shown(self.batch('Rest of a message.\n', 'c', 3, False)))

    def test_one_record_per_message_with_the_fields_of_the_schema(self):
        self.message('DONE: users can now export.')
        [record] = self.records()
        self.assertEqual(set(record), {'v', 'ts', 'sid', 'pid', 'kind', 'origin', 'visible',
                                       'label', 'gate', 'text'})
        self.assertEqual((record['v'], record['sid'], record['pid'], record['kind']), (1, 's1', 'p1', 'message'))
        self.assertRegex(record['ts'], TS)
        day = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d')
        self.assertTrue((self.state/'log'/f'{day}.jsonl').exists())
        self.assertEqual((self.state/'log'/f'{day}.jsonl').stat().st_mode & 0o777, 0o600)

    def test_empty_fields_survive_the_separator(self):
        self.assertTrue(self.shown(self.batch('DONE: users can now export.', 'e', pid=None)))
        [record] = self.records()
        self.assertEqual((record['pid'], record['label'], record['visible']), ('', 'DONE', True))

    def test_long_text_is_capped(self):
        self.message('Routine ' + 'x'*9000)
        self.assertEqual(len(self.records()[0]['text']), 8000)

    def test_the_turn_learns_what_was_shown_hidden_and_logged(self):
        self.message('ANSWER: yes, Friday holds.')
        self.message('Routine note,\nwith a second line.')
        turn = self.turn()
        self.assertIn('visible=ANSWER', turn)
        self.assertIn('hidden_final=Routine note, with a second line.', turn)
        for text in ('ANSWER: yes, Friday holds.', 'Routine note,\nwith a second line.'):
            self.assertIn('logged=' + hashlib.sha1(text.encode()).hexdigest(), turn)
        last = int((self.state/'status/last-visible').read_text())
        self.assertLess(abs(last - time.time()), 60)

    def test_the_message_record_carries_the_turn_origin(self):
        self.message('Note without a prompt record.', pid='none')
        self.prompt('<task-notification>\n<summary>done</summary>', pid='auto')
        self.message('Note in a woken turn.', pid='auto')
        self.prompt('Can you check?', pid='mixed')
        self.prompt('<task-notification>x', pid='mixed')
        self.message('Note in a mixed turn.', pid='mixed')
        origins = [r['origin'] for r in self.records('message')]
        self.assertEqual(origins, ['typed', 'auto', 'mixed'])


class FailOpen(Board):
    def test_broken_input_shows(self):
        result = subprocess.run(['bash', str(HOOKS/'board-display.sh')], input='{not json', text=True,
                                capture_output=True, env=self.env(), timeout=10)
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_an_unsafe_message_id_shows_and_writes_nothing(self):
        self.assertTrue(self.shown(self.batch('Routine note.', '../escape')))
        self.assertFalse((self.state/'escape.v').exists())
        self.assertFalse((self.state/'log').exists())

    def test_a_failing_jq_shows(self):
        fake = self.base/'bin'
        fake.mkdir()
        (fake/'jq').write_text('#!/bin/sh\nexit 1\n')
        (fake/'jq').chmod(0o755)
        result = self.batch('Routine note.', PATH=f'{fake}:{os.environ["PATH"]}')
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_an_unwritable_state_shows(self):
        (self.state/'msg').write_text('a file where a directory belongs')
        self.assertTrue(self.shown(self.batch('Routine note.')))

    def day_file(self):
        day = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d')
        (self.state/'log').mkdir(mode=0o700, exist_ok=True)
        path = self.state/'log'/f'{day}.jsonl'
        path.touch(mode=0o600)
        return path

    @unittest.skipIf(os.geteuid() == 0, 'root writes a read-only file')
    def test_an_unwritable_log_shows_the_message(self):
        self.day_file().chmod(0o400)
        self.assertTrue(self.shown(self.batch('Routine note three.', 'u3')))
        self.assertTrue(self.hidden(self.batch('Routine start.\n', 'u4', 0, False)))
        self.assertTrue(self.shown(self.batch('Routine end.', 'u4', 1, True)))

    def test_a_held_log_lock_shows_the_message(self):
        path = self.day_file()
        holder = subprocess.Popen(['flock', str(path), 'sleep', '5'])
        try:
            time.sleep(0.3)
            self.assertTrue(self.shown(self.batch('Routine note while locked.', 'l1')))
        finally:
            holder.kill()
            holder.wait()
        self.assertNotIn('Routine note while locked.', path.read_text())

    def test_malformed_fields_show(self):
        for payload in ({'message_id': 'x1', 'prompt_id': 'p1', 'index': '0', 'final': True,
                         'delta': 'DONE: users can export.'},
                        {'message_id': 'x2', 'prompt_id': 'p1', 'index': 0, 'final': True,
                         'delta': ['DONE: users can export.']},
                        {'message_id': 'x3', 'prompt_id': 'p1', 'index': 0, 'final': True, 'delta': 7},
                        {'message_id': 'x4', 'prompt_id': 'p1', 'index': 1.5, 'final': True,
                         'delta': 'Routine note.'}):
            self.assertTrue(self.shown(self.hook('board-display.sh', payload)), payload)

    def test_no_mode_file_prints_no_error(self):
        (self.state/'mode').unlink()
        result = self.batch('Routine note.')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))


class Concurrency(Board):
    def test_parallel_writers_leave_whole_lines(self):
        env = self.env()
        procs = []
        for n in range(24):
            payload = {'session_id': 's1', 'prompt_id': f'p{n % 3}', 'message_id': f'c{n}',
                       'index': 0, 'final': True, 'delta': f'Note {n} ' + 'y'*3000}
            procs.append(subprocess.Popen(['bash', str(HOOKS/'board-display.sh')], stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, text=True, env=env))
            procs[-1].stdin.write(json.dumps(payload))
            procs[-1].stdin.close()
        for proc in procs:
            proc.wait(timeout=30)
        records = self.records('message')
        self.assertEqual(sorted(int(r['text'].split()[1]) for r in records), list(range(24)))


class Speed(Board):
    def test_the_display_hook_is_fast(self):
        self.message('warm up')
        started = time.monotonic()
        for n in range(10):
            self.batch(f'Routine note {n}.\n', f's{n}', 0, False)
        self.assertLess((time.monotonic() - started)/10, 0.1, 'about 35 ms expected; no Python start-up')


class Prompt(Board):
    def test_no_board_state_or_mode_off_writes_nothing(self):
        self.assertEqual(self.prompt('Hello', board=False).stdout, '')
        (self.state/'mode').write_text('off\n')
        (self.state/'feedback').write_text('a note')
        self.assertEqual(self.prompt('Hello').stdout, '')
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), ['config', 'feedback', 'mode'])

    def test_a_typed_prompt_is_logged_typed_and_cut(self):
        self.assertEqual(self.prompt('Can you check the export?' + 'z'*5000).stdout, '')
        [record] = self.records()
        self.assertEqual((record['kind'], record['origin'], record['visible']), ('prompt', 'typed', False))
        self.assertEqual(len(record['text']), 4000)
        self.assertRegex(record['ts'], TS)
        self.assertEqual(self.turn(), ['origin=typed'])

    def test_notifications_wakes_and_the_conductor_are_auto(self):
        for n, text in enumerate(('<task-notification>\n<task-id>a1</task-id>\n<summary>Agent done</summary>',
                                  '  \n<task-notification>x', '[wake] check the review',
                                  WAKE + ' The usage limit has reset.')):
            self.prompt(text, pid=f'a{n}')
            self.assertEqual(self.turn(f'a{n}'), ['origin=auto'], text)

    def test_other_shapes_are_typed(self):
        for n, text in enumerate(('Please read <task-notification> later', 'wake up', 'Squad conductor, hello',
                                  'The note says ' + WAKE)):
            self.prompt(text, pid=f't{n}')
            self.assertEqual(self.turn(f't{n}'), ['origin=typed'], text)

    def test_two_prompts_in_one_turn_accumulate(self):
        self.prompt('Can you check?')
        self.prompt('<task-notification>x')
        self.assertEqual(self.turn(), ['origin=typed', 'origin=auto'])

    def test_feedback_is_given_once_and_removed(self):
        (self.state/'feedback').write_text('Your last DONE ran to 140 words; keep it under 120.\n')
        out = json.loads(self.prompt('Next?').stdout)
        context = out['hookSpecificOutput']
        self.assertEqual(context['hookEventName'], 'UserPromptSubmit')
        self.assertIn('140 words', context['additionalContext'])
        self.assertFalse((self.state/'feedback').exists())
        self.assertEqual(self.prompt('And now?').stdout, '')

    def test_a_switch_since_the_session_started_is_told_once(self):
        self.assertEqual(self.prompt('One').stdout, '')
        later = time.time() + 5
        os.utime(self.state/'mode', (later, later))
        out = json.loads(self.prompt('Two').stdout)
        self.assertIn('Board chat is on', out['hookSpecificOutput']['additionalContext'])
        self.assertEqual(self.prompt('Three').stdout, '')


class ModeRecords(Fixture):
    def mode_records(self):
        out = []
        for path in sorted((self.state/'log').glob('*.jsonl')):
            out += [json.loads(l) for l in path.read_text().splitlines() if '"mode"' in l]
        return [r for r in out if r['kind'] == 'mode']

    def test_the_switch_writes_a_mode_record(self):
        self.command('on')
        self.command('off')
        records = self.mode_records()
        self.assertEqual([r['text'] for r in records][-2:], ['on', 'off'])
        for record in records:
            self.assertRegex(record['ts'], TS)
            self.assertEqual(record['origin'], 'typed')

    def test_status_writes_no_record(self):
        self.command('status')
        self.assertFalse((self.state/'log').exists())

    def test_session_start_records_a_changed_mode_only(self):
        self.hook('board-session.sh')
        self.hook('board-session.sh', {'session_id': 'fixture', 'source': 'resume'})
        self.assertEqual([r['text'] for r in self.mode_records()], ['on'])
        self.write_settings('board_chat: off\n')
        self.hook('board-session.sh', {'session_id': 'fixture', 'source': 'compact'})
        self.assertEqual([r['text'] for r in self.mode_records()], ['on', 'off'])


class LogCommand(Board):
    def setUp(self):
        super().setUp()
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        self.today = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d')

        def rec(ago, **kw):
            base = {'v': 1, 'ts': (now - ago).strftime('%Y-%m-%dT%H:%M:%SZ'), 'sid': 's1', 'pid': 'p',
                    'kind': 'message', 'origin': 'auto', 'visible': False, 'label': '', 'gate': '', 'text': ''}
            base.update(kw)
            return json.dumps(base)
        log = self.state/'log'
        log.mkdir()
        (log/f'{self.today}.jsonl').write_text('\n'.join([
            rec(dt.timedelta(hours=5), kind='prompt', origin='typed', text='Old question?\nsecond line'),
            rec(dt.timedelta(minutes=30), text='Review passed; merging next.'),
            '{broken',
            rec(dt.timedelta(minutes=10), visible=True, label='ANSWER', origin='typed',
                text='ANSWER: yes.\nNeed from you: nothing.'),
        ]) + '\n')
        (log/'2026-01-05.jsonl').write_text(rec(dt.timedelta(days=300), text='From an old day.') + '\n')

    def log(self, *args):
        return self.command('log', *args)

    def test_it_prints_today_in_order_as_plain_text(self):
        result = self.log()
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertLess(out.index('Old question?'), out.index('Review passed'))
        self.assertLess(out.index('Review passed'), out.index('ANSWER: yes.'))
        self.assertIn('Need from you: nothing.', out)
        self.assertRegex(out, r'\d\d:\d\d prompt typed: Old question\?')
        self.assertRegex(out, r'\d\d:\d\d message typed shown ANSWER: ANSWER: yes\.')
        self.assertNotIn('From an old day', out)
        self.assertNotIn('{', out)

    def test_shown_since_and_day_filter(self):
        shown = self.log('--shown').stdout
        self.assertIn('ANSWER: yes.', shown)
        self.assertNotIn('Review passed', shown)
        since = self.log('--since', '2h').stdout
        self.assertIn('Review passed', since)
        self.assertNotIn('Old question', since)
        self.assertIn('From an old day', self.log('--day', '2026-01-05').stdout)

    def test_since_reaches_back_across_days(self):
        self.assertIn('From an old day', self.log('--since', '400d').stdout)

    def test_bad_options_are_refused(self):
        for args in (('--since', 'soon'), ('--day', 'monday'), ('--loud',)):
            result = self.log(*args)
            self.assertEqual(result.returncode, 2, args)
            self.assertIn('usage', result.stderr)

    def test_an_empty_log_says_so(self):
        result = self.log('--day', '2026-01-06')
        self.assertEqual(result.returncode, 0)
        self.assertIn('No entries', result.stdout)

    def test_the_cli_routes_squad_log_for_claude_code(self):
        result = subprocess.run([str(ROOT/'bin/squad'), '--harness', 'claude-code', 'log', '--shown'],
                                text=True, capture_output=True, env=self.env(board=False), cwd=self.project)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ANSWER: yes.', result.stdout)
        refused = subprocess.run([str(ROOT/'bin/squad'), '--harness', 'codex', 'log'],
                                 text=True, capture_output=True, env=self.env(board=False), cwd=self.project)
        self.assertNotEqual(refused.returncode, 0)


class HookEntries(unittest.TestCase):
    def setUp(self):
        self.hooks = json.loads((PLUGIN/'hooks/hooks.json').read_text())['hooks']

    def entry(self, event, script):
        groups = [g for g in self.hooks.get(event, []) if any(script in h['command'] for h in g['hooks'])]
        self.assertEqual(len(groups), 1, script)
        self.assertNotIn('matcher', groups[0], event + ' ignores matchers')
        self.assertEqual(len(groups[0]['hooks']), 1)
        return groups[0]['hooks'][0]

    def test_display_and_prompt_have_their_own_entries(self):
        self.assertEqual(self.entry('MessageDisplay', 'board-display.sh')['timeout'], 3)
        self.assertEqual(self.entry('UserPromptSubmit', 'board-prompt.sh')['timeout'], 5)

    def test_the_new_hooks_and_the_library_use_no_python(self):
        for path in (HOOKS/'board-display.sh', HOOKS/'board-prompt.sh', PLUGIN/'scripts/lib/board.sh'):
            self.assertNotRegex(path.read_text(), r'\bpython3?\b', path.name)


if __name__ == '__main__':
    unittest.main()
