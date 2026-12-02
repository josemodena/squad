"""Board chat, piece four: housekeeping, the tool checks and what the reviews left.

The hooks run as the harness runs them, against a temporary state directory, as
in the other board chat tests. No model is called and no real session is touched.
"""
import concurrent.futures
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import unittest

from test_board_chat import Fixture, HOOKS, PLUGIN, ROOT, record
from test_board_stop import NOTE, StopFixture, WEDNESDAY, epoch

DAY = 86400


class Housekeeping(Fixture):
    """Session start prunes the work log and clears what interrupted messages left."""

    def setUp(self):
        super().setUp()
        self.today = dt.datetime.now(dt.timezone.utc).date()
        for name in ('log', 'turn', 'msg'):
            (self.state/name).mkdir(parents=True, exist_ok=True)

    def day_file(self, days_ago, age=None):
        path = self.state/'log'/f'{self.today - dt.timedelta(days=days_ago)}.jsonl'
        path.write_text('{}\n')
        if age is not None:
            self.age(path, age)
        return path

    def age(self, path, seconds):
        when = time.time() - seconds
        os.utime(path, (when, when))
        return path

    def start(self, payload=None, **env):
        result = self.hook('board-session.sh', payload, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_day_logs_older_than_the_retention_go_and_the_rest_stay(self):
        self.write_settings('board_chat: on\nboard_log_days: 5\n')
        old, edge, recent = self.day_file(6), self.day_file(4), self.day_file(0)
        other = self.state/'log'/'notes.txt'
        other.write_text('not a day log\n')
        self.age(other, 90*DAY)
        self.start()
        self.assertFalse(old.exists())
        self.assertTrue(edge.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(other.exists(), 'only day logs are pruned')

    def test_the_default_keeps_thirty_days(self):
        kept, gone = self.day_file(29), self.day_file(31)
        self.start()
        self.assertTrue(kept.exists())
        self.assertFalse(gone.exists())

    def test_today_s_log_is_never_touched_even_when_old_on_disk(self):
        self.write_settings('board_chat: on\nboard_log_days: 1\n')
        today = self.day_file(0, age=40*DAY)
        self.start()
        self.assertTrue(today.exists())

    def test_a_retention_that_is_not_a_whole_number_prunes_nothing(self):
        for value in ('0', 'never', '-3'):
            self.write_settings(f'board_chat: on\nboard_log_days: {value}\n')
            old = self.day_file(90)
            self.start()
            self.assertTrue(old.exists(), value)

    def test_leftovers_of_interrupted_messages_older_than_a_day_go(self):
        stale = [self.state/'turn'/'p-old', self.state/'turn'/'p-old.blocked',
                 self.state/'msg'/'m-old.v', self.state/'msg'/'m-old.txt']
        fresh = [self.state/'turn'/'p-now', self.state/'msg'/'m-now.v', self.state/'msg'/'m-now.txt']
        for path in stale + fresh:
            path.write_text('x\n')
        for path in stale:
            self.age(path, 2*DAY)
        self.age(fresh[0], 20*3600)
        self.start()
        for path in stale:
            self.assertFalse(path.exists(), path.name)
        for path in fresh:
            self.assertTrue(path.exists(), path.name)

    def test_a_compaction_keeps_a_long_turn_s_leftovers(self):
        # A session start caused by compaction can fall inside a turn: its turn file
        # and once-per-turn mark stay, so a later stop of that turn never blocks twice.
        kept = [self.state/'turn'/'p-long', self.state/'turn'/'p-long.blocked', self.state/'msg'/'m-long.v']
        for path in kept:
            path.write_text('x\n')
            self.age(path, 2*DAY)
        self.start(payload={'session_id': 'fixture', 'source': 'compact'})
        for path in kept:
            self.assertTrue(path.exists(), path.name)
        for source in ('startup', 'resume', 'clear'):
            for path in kept:
                path.write_text('x\n')
                self.age(path, 2*DAY)
            self.start(payload={'session_id': 'fixture', 'source': source})
            for path in kept:
                self.assertFalse(path.exists(), source + ' ' + path.name)

    def test_a_compaction_still_prunes_old_day_logs(self):
        self.write_settings('board_chat: on\nboard_log_days: 5\n')
        old = self.day_file(9)
        self.start(payload={'session_id': 'fixture', 'source': 'compact'})
        self.assertFalse(old.exists())

    def test_it_prunes_with_the_mode_off_too(self):
        self.write_settings('board_chat: off\nboard_log_days: 2\n')
        old = self.day_file(10)
        self.start()
        self.assertFalse(old.exists())

    def test_nothing_happens_outside_a_board_session(self):
        old = self.day_file(90)
        result = self.hook('board-session.sh', board=False)
        self.assertEqual((result.returncode, result.stdout), (0, ''))
        self.assertTrue(old.exists())

    def test_housekeeping_lists_then_prunes_the_work_log(self):
        self.write_settings('board_chat: on\nboard_log_days: 3\n')
        old, kept = self.day_file(8), self.day_file(1)
        run = lambda *a: subprocess.run(
            ['bash', str(PLUGIN/'scripts/housekeeping.sh'), '--skip-docker', *a], text=True,
            capture_output=True, env=self.env(board=False), cwd=self.project, timeout=60)
        dry = run('--dry-run')
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn('would delete log/' + old.name, dry.stdout)
        self.assertTrue(old.exists())
        real = run()
        self.assertEqual(real.returncode, 0, real.stderr)
        self.assertIn('deleted log/' + old.name, real.stdout)
        self.assertFalse(old.exists())
        self.assertTrue(kept.exists())


def path_without(*names):
    """A PATH directory with every command on PATH except the named ones."""
    import tempfile
    target = Path(tempfile.mkdtemp(prefix='squad-path-'))
    for directory in os.environ.get('PATH', '').split(os.pathsep):
        if not os.path.isdir(directory):
            continue
        for entry in os.listdir(directory):
            source = os.path.join(directory, entry)
            if entry in names or (target/entry).exists() or not os.access(source, os.X_OK):
                continue
            try:
                (target/entry).symlink_to(source)
            except OSError:
                pass
    return target


class TheToolChecks(Fixture):
    def setUp(self):
        super().setUp()
        self.bare = path_without('flock')
        self.addCleanup(shutil.rmtree, self.bare, True)

    def doctor(self, **env):
        return subprocess.run([str(ROOT/'bin/squad'), '--harness', 'claude-code', 'doctor', '--offline'],
                              text=True, capture_output=True, cwd=self.project, timeout=60,
                              env=self.env(board=False, **env))

    def board_line(self, out):
        return [line for line in out.splitlines() if 'board chat' in line.lower()]

    def test_doctor_names_jq_and_flock_when_board_chat_is_on(self):
        [line] = self.board_line(self.doctor().stdout)
        self.assertTrue(line.startswith('OK'), line)
        self.assertIn('jq', line)
        self.assertIn('flock', line)

    def test_doctor_says_plainly_what_a_missing_tool_costs(self):
        result = self.doctor(PATH=str(self.bare))
        [line] = self.board_line(result.stdout)
        self.assertTrue(line.startswith('FAIL'), line)
        self.assertIn('flock', line)
        self.assertNotIn('jq', line.split(':')[0])
        self.assertIn('every message shows', line)
        self.assertNotEqual(result.returncode, 0)

    def test_doctor_says_nothing_about_board_chat_when_it_is_off(self):
        self.write_settings('board_chat: off\n')
        self.assertEqual(self.board_line(self.doctor().stdout), [])

    def test_two_missing_tools_are_named_with_are(self):
        bare = path_without('flock', 'jq')
        self.addCleanup(shutil.rmtree, bare, True)
        [line] = self.board_line(self.doctor(PATH=str(bare)).stdout)
        self.assertIn('jq and flock are missing', line)
        self.assertIn('flock is missing', self.board_line(self.doctor(PATH=str(self.bare)).stdout)[0])
        result = self.hook('board-session.sh', PATH=str(bare))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('jq and flock are missing', result.stdout)

    def test_session_start_tells_the_pm_when_a_tool_is_missing(self):
        result = self.hook('board-session.sh', PATH=str(self.bare))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('flock', result.stdout)
        self.assertIn('every message shows', result.stdout)


class TheInitQuestion(unittest.TestCase):
    def step(self, number):
        skill = (PLUGIN/'skills/init/SKILL.md').read_text()
        match = re.search(r'(?ms)^### ' + str(number) + r'\. .*?(?=^### )', skill)
        self.assertIsNotNone(match, f'no step {number}')
        return ' '.join(match.group(0).split())

    def test_writing_the_settings_keeps_an_existing_project_s_board_chat_value(self):
        # The template carries board_chat: on, and step 3 copies it and fills in the
        # answers; an existing project is never asked, so step 3 itself must say what
        # it gets, or the copy would switch board chat on.
        template = (PLUGIN/'skills/init/assets/squad.local.md').read_text()
        self.assertRegex(template, r'(?m)^board_chat: on$')
        write = self.step(3)
        self.assertIn('existing `board_chat` value is kept', write)
        self.assertIn('`board_chat: off` is written when the key is missing', write)
        # It comes before the copy is filled in, not after the file is written.
        self.assertLess(write.index('`board_chat`'), write.index('Create the two release-review files'))
        # And the question agrees: an existing project is not asked.
        self.assertIn('already has a settings file, do not ask', self.step(2))

    def test_a_new_project_is_offered_board_chat_on_and_an_existing_one_stays_off(self):
        skill = (PLUGIN/'skills/init/SKILL.md').read_text()
        self.assertRegex(skill, r'\*\*Board chat\*\*')
        self.assertIn('squad board-chat on', skill)
        template = (PLUGIN/'skills/init/assets/squad.local.md').read_text()
        self.assertRegex(template, r'(?m)^board_chat: on$')
        settings = (PLUGIN/'scripts/lib/settings.sh').read_text()
        self.assertIn(': "${SQUAD_BOARD_CHAT:=off}"', settings)


class TheStopHookAtScale(StopFixture):
    """About 20,000 records a day, the size a busy day reached in review."""

    def setUp(self):
        super().setUp()
        self.config(status_time='17:30', quiet_days='2')
        for days_ago in range(3):
            when = WEDNESDAY - dt.timedelta(days=days_ago)
            lines = []
            for i in range(20_000):
                at = (when.replace(hour=9) + dt.timedelta(seconds=i)).strftime('%Y-%m-%dT%H:%M:%SZ')
                kind = 'prompt' if i % 3 == 0 else 'message'
                lines.append(json.dumps({'v': 1, 'ts': at, 'sid': 's', 'pid': f'p{i // 3}', 'kind': kind,
                                         'origin': 'auto', 'visible': False, 'label': '', 'gate': '',
                                         'text': 'Review passed on the export piece; merging next.'}))
            if days_ago == 0:
                lines.append(json.dumps(self.shown('STATUS 2 December: on track for Friday.\n'
                                                   'Need from you: nothing.', 'STATUS', pid='s0',
                                                   when=WEDNESDAY.replace(hour=17, minute=45))))
            (self.state/'log'/f'{when:%Y-%m-%d}.jsonl').write_text('\n'.join(lines) + '\n')

    def test_a_stop_reads_only_what_each_check_needs(self):
        timings = []
        for n in range(3):
            pid = f'big-{n}'
            self.turn_file(pid, 'origin=auto')
            started = time.monotonic()
            self.no_block(self.stop('Nothing new.', pid=pid, now=WEDNESDAY))
            timings.append(time.monotonic() - started)
        self.assertLess(sorted(timings)[1], 0.5, f'median {sorted(timings)[1]:.3f}s; the aim is 0.2s')


class TheNotesHeader(StopFixture):
    def test_parallel_stops_write_the_header_once(self):
        text = 'DECISION by 4 December: ship the export now or wait a week?'
        pids = [f'par-{i}' for i in range(8)]
        for pid in pids:
            self.ask(NOTE, pid=pid)
            self.say(text, pid=pid)
        with concurrent.futures.ThreadPoolExecutor(len(pids)) as pool:
            for result in pool.map(lambda pid: self.stop(text, pid=pid), pids):
                self.assertEqual(result.returncode, 0, result.stderr)
        notes = self.feedback()
        self.assertEqual(notes.count('Notes on messages you showed'), 1, notes)
        self.assertEqual(notes.count('Need from you'), len(pids))


class TheCues(StopFixture):
    def test_routine_notes_with_review_words_cost_no_continuation(self):
        for i, note in enumerate(('Review approved; merging next.',
                                  'Security review passed on the export piece.',
                                  'The reviewer approved the change and it is merged.',
                                  'Kept the confidential fixture out of the package.',
                                  'Legal wording in the footer updated as planned.',
                                  'The retry slipped past the flaky step and passed.',
                                  'Review passed; approved and merged.',
                                  'Security review passed.',
                                  'The release slipped past Friday.',
                                  'I will run the tests and then you can see the result.',
                                  'Labelled the piece action-for-decider as planned.')):
            pid = f'routine-{i}'
            self.ask(NOTE, pid=pid)
            self.say(note, pid=pid)
            self.no_block(self.stop(note, pid=pid))

    def asks(self, note, cue, pid):
        self.ask(NOTE, pid=pid)
        self.say(note, pid=pid)
        reason = self.block(self.stop(note, pid=pid))
        self.assertIn(f"'{cue}'", reason.lower())

    def test_wording_addressed_to_the_decider_still_asks(self):
        for i, (note, cue) in enumerate((('I need your approval for the extra spend.', 'need your approval'),
                                         ('The Decider must choose the launch date.', 'the decider must'),
                                         ('Can you confirm the supplier by Friday?', 'can you'),
                                         ('The export is now at risk for Friday.', 'at risk'),
                                         ('Waiting on the Decider to approve the scope change.',
                                          'waiting on the decider'),
                                         ('Blocked until the decider replies.', 'decider'),
                                         ('Customer data was exposed in the log output.', 'exposed'))):
            self.asks(note, cue, f'cue-{i}')

    def test_the_word_decider_on_its_own_asks(self):
        self.asks('Blocked until the decider replies.', 'decider', 'cue-decider')

    def test_a_hyphenated_decider_label_is_not_a_cue(self):
        note = 'Moved the piece under action-for-decider; nothing else changed.'
        self.ask(NOTE, pid='cue-label')
        self.say(note, pid='cue-label')
        self.no_block(self.stop(note, pid='cue-label'))

    def test_need_a_decision_asks(self):
        self.asks('I need a decision on whether to drop the import.', 'need a decision', 'cue-need')

    def test_should_i_and_shall_i_ask(self):
        self.asks('Should I merge now or wait?', 'should i', 'cue-should')
        self.asks('Shall I drop the import?', 'shall i', 'cue-shall')

    def test_waiting_on_or_for_you_or_the_decider_asks(self):
        self.asks('Waiting for you before the release.', 'waiting for you', 'cue-wait-you')
        self.asks('Still waiting for the decider on the scope.', 'waiting for the decider', 'cue-wait-decider')

    def test_exposed_leaked_and_overrun_ask(self):
        self.asks('Customer data was exposed in the log output.', 'exposed', 'cue-exposed')
        self.asks('A token leaked into the build output.', 'leaked', 'cue-leaked')
        self.asks('Overrun of 30% on the sprint budget.', 'overrun', 'cue-overrun')


class TheOncePerTurnMark(StopFixture):
    def test_the_mark_is_looked_up_only_for_a_safe_id(self):
        text = (HOOKS/'board-stop.sh').read_text()
        [line] = [l for l in text.splitlines() if '.blocked" ]' in l and '-e' in l]
        self.assertIn('board_safe_id "$pid"', line)

    def test_the_mark_survives_a_later_stop_of_the_same_prompt(self):
        self.ask()
        self.say('Yes, Friday holds.')
        self.block(self.stop('Yes, Friday holds.'))
        self.no_block(self.stop('Yes, Friday holds.', active=True))
        self.no_block(self.stop('Yes, Friday holds.'))
        self.assertEqual(len(self.records('block')), 1)

    def test_a_new_prompt_with_that_id_may_block_again(self):
        self.ask()
        self.say('Yes, Friday holds.')
        self.block(self.stop('Yes, Friday holds.'))
        self.no_block(self.stop('Yes, Friday holds.', active=True))
        self.ask('And the invoices?')
        self.say('They hold too.')
        self.block(self.stop('They hold too.'))


class TheReadBackCap(Fixture):
    def test_when_shown_messages_fill_the_cap_it_says_hidden_entries_were_left_out(self):
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        path = self.state/'log'/f'{now:%Y-%m-%d}.jsonl'
        path.parent.mkdir(parents=True)
        lines = [json.dumps(record(now - dt.timedelta(minutes=i), visible=True, label='DONE',
                                   text='DONE: users can export invoices. ' * 20)) for i in range(40)]
        lines.append(json.dumps(record(now, text='Review passed; merging next.')))
        path.write_text('\n'.join(lines) + '\n')
        result = self.hook('board-session.sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLessEqual(len(result.stdout), 9000)
        self.assertIn('Hidden entries were left out', result.stdout)
        self.assertIn('squad log', result.stdout)

    def test_a_turn_record_without_text_is_not_read_back(self):
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        path = self.state/'log'/f'{now:%Y-%m-%d}.jsonl'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(record(now, kind='turn', text='')) + '\n'
                        + json.dumps(record(now, kind='turn', text='Checked the board.')) + '\n')
        out = self.hook('board-session.sh').stdout
        self.assertIn('turn auto: Checked the board.', out)
        self.assertNotRegex(out, r'turn auto: *\n')


if __name__ == '__main__':
    unittest.main()
