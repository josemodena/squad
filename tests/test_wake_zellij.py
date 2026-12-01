"""Opt-in real-Zellij proof of the wake: a throwaway session, a stand-in program
in place of the harness, and an attached client looking at another tab.

    SQUAD_TEST_ZELLIJ=1 python3 -m unittest tests.test_wake_zellij -v

It creates its own uniquely named zellij session and removes it afterwards. It
never touches another session.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
WAKE = ROOT / 'plugins/claude-code/squad/scripts/wake.py'

STAND_IN = r'''#!/usr/bin/env python3
"""Draws an input box like the harness, shows what is typed inside it, and
records every line it receives when Enter is pressed."""
import json, os, shutil, signal, subprocess, sys, termios, tty
base = os.environ['WAKE_FIXTURE']
comm = open('/proc/self/comm').read().strip()
def hook(name, **fields):
    event = {'session_id': 'fixture-session', 'hook_event_name': name, **fields}
    subprocess.run([sys.executable, os.environ['WAKE_SCRIPT'], 'hook'], input=json.dumps(event), text=True,
                   env={**os.environ, 'SQUAD_HARNESS_COMM': comm})
buffer = ''
def box(*_):
    width = max(20, shutil.get_terminal_size((80, 24)).columns - 4)
    rows = [buffer[i:i + width] for i in range(0, len(buffer), width)] or ['']
    body = '\r\n'.join(('\u276f ' if i == 0 else '  ') + row for i, row in enumerate(rows))
    # The terminal is raw, so every line ends with a carriage return too.
    sys.stdout.write('\x1b[2J\x1b[H' + 'stand-in harness\r\n' + '\u2500' * 60 + '\r\n' + body + '\r\n'
                     + '\u2500' * 60 + '\r\n' + '  ? for shortcuts\r\n')
    sys.stdout.flush()
signal.signal(signal.SIGWINCH, box)
hook('SessionStart', source='startup')
hook('UserPromptSubmit', prompt='first task')
hook('Stop', background_tasks=[], session_crons=[])
tty.setraw(sys.stdin.fileno(), termios.TCSANOW)
box()
while True:
    char = os.read(sys.stdin.fileno(), 4096).decode('utf-8', 'replace')
    if not char:
        break
    for c in char.replace('\x1b[200~', '').replace('\x1b[201~', ''):
        if c in '\r\n':
            with open(os.path.join(base, 'received.jsonl'), 'a') as out:
                out.write(json.dumps(buffer) + '\n')
            buffer = ''
        elif c >= ' ':
            buffer += c
    box()
'''


@unittest.skipUnless(os.environ.get('SQUAD_TEST_ZELLIJ') == '1' and shutil.which('zellij') and shutil.which('script'),
                     'set SQUAD_TEST_ZELLIJ=1 for the real-Zellij wake proof')
class ZellijWake(unittest.TestCase):
    def test_the_message_reaches_the_watched_tab_while_another_is_focused(self):
        with tempfile.TemporaryDirectory(prefix='squad-wake-zellij-') as tmp:
            base = Path(tmp)
            session = 'squad-wake-fixture-' + uuid.uuid4().hex[:10]
            (base / 'project/.claude').mkdir(parents=True)
            (base / 'project/.claude/squad.local.md').write_text(
                '---\nrepository: example/project\nscratch_root: %s/scratch\nchief_of_staff: Lead\n'
                'conductor_session: %s\n---\n' % (base, session))
            (base / 'board.json').write_text(json.dumps(
                [{'number': 1, 'title': 'A piece', 'archived': False, 'fields': {'Status': 'In progress'}}]))
            stand_in = base / 'stand-in.py'
            stand_in.write_text(STAND_IN)
            (base / 'layout.kdl').write_text(
                'layout {\n  tab name="lead" {\n    pane command="%s" { args "%s"; }\n  }\n'
                '  tab name="other" focus=true {\n    pane command="sleep" { args "100000"; }\n  }\n}\n'
                % (sys.executable, stand_in))
            env = {k: v for k, v in os.environ.items() if not k.startswith(('ZELLIJ', 'SQUAD_', 'CLAUDE_'))}
            env.update({'WAKE_FIXTURE': str(base), 'WAKE_SCRIPT': str(WAKE),
                        'SQUAD_SETTINGS': str(base / 'project/.claude/squad.local.md')})
            client = None
            try:
                subprocess.run(['zellij', '--layout', str(base / 'layout.kdl'), 'attach', '--create-background',
                                session], env=env, check=True, capture_output=True, timeout=30)
                client = subprocess.Popen(['script', '-qfc', 'stty cols 120 rows 40; zellij attach ' + session,
                                           '/dev/null'], env={**env, 'TERM': 'xterm-256color'},
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, start_new_session=True)
                def action(*args):
                    return subprocess.run(['zellij', '--session', session, 'action', *args], env=env,
                                          capture_output=True, text=True, timeout=15)
                for _ in range(40):
                    if 'terminal_' in action('list-clients').stdout and \
                            (base / 'scratch/conductor-sessions/fixture-session.json').exists():
                        break
                    time.sleep(0.5)
                action('go-to-tab-name', 'other')
                time.sleep(1)
                before = action('list-clients').stdout
                tick_env = {**env, 'SQUAD_CONDUCTOR_BOARD_JSON': str(base / 'board.json'),
                            'SQUAD_CONDUCTOR_NOW': str(time.time() + 1200)}
                out = subprocess.run([sys.executable, str(WAKE), 'tick', '--session', session, '--tab', 'lead'],
                                     env=tick_env, capture_output=True, text=True, timeout=60).stdout
                self.assertTrue(out.startswith('wake\twake 1 of 4'), out)
                for _ in range(20):
                    if (base / 'received.jsonl').exists():
                        break
                    time.sleep(0.25)
                received = [json.loads(line) for line in (base / 'received.jsonl').read_text().splitlines()]
                self.assertEqual(len(received), 1)
                self.assertTrue(received[0].startswith('Squad conductor, automatic wake-up.'))
                after = action('list-clients').stdout
                self.assertEqual(before, after, 'the attached client changed tab or pane')
                self.assertIn('name: other', action('current-tab-info').stdout)
            finally:
                if client:
                    client.terminate()
                    try:
                        client.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        client.kill()
                        client.wait(timeout=10)
                subprocess.run(['zellij', 'kill-session', session], env=env, capture_output=True, timeout=15)
                subprocess.run(['zellij', 'delete-session', '--force', session], env=env, capture_output=True,
                               timeout=15)


if __name__ == '__main__':
    unittest.main()
