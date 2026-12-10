"""The labelled-message rule: one text, in the management role file (Claude Code).

Board chat held the rule in its own file and enforced it with hooks. The
hooks are gone; the rule's labels, questions and forms live in the
management role file, which the launcher passes as part of that session's
system prompt, and the skills that need the rule cite that file.

The old rule file had a 2,500-character cap. This file is the whole management
role, longer than the rule alone, so it has no size cap; the labelled messages
themselves keep their word limits (see the limits test).
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'plugins/claude-code/squad'
ROLE = PLUGIN / 'docs/roles/pm-management.md'
LABELS = ('DECISION', 'WARNING', 'DONE', 'STATUS', 'ANSWER')


class TheRule(unittest.TestCase):
    def setUp(self):
        self.text = ROLE.read_text()

    def test_every_label_has_a_form(self):
        for label in LABELS:
            self.assertRegex(self.text, r'(?m)^' + label + r'\b', label + ' has no form')

    def test_the_labelling_questions_are_in_order(self):
        questions = re.findall(r'(?m)^(\d)\. .*\? (DECISION|WARNING|DONE|STATUS|The next STATUS)', self.text)
        self.assertEqual([n for n, _ in questions], ['1', '2', '3', '4', '5', '6'])

    def test_every_labelled_message_keeps_its_limits(self):
        for limit in ('25 words or fewer', 'DONE and STATUS under 120 words', 'DECISION and WARNING under 180',
                      'No issue or pull request numbers, branches, hashes, paths, agent or tool names',
                      'Need from you: nothing.'):
            self.assertIn(limit, self.text)

    def test_the_only_unlabelled_reply_is_the_dot(self):
        self.assertIn('opens with a label: DECISION, WARNING, DONE, STATUS or ANSWER', self.text)
        self.assertIn('`·`', self.text)

    def test_the_inline_relay_text_is_single_quoted(self):
        # In double quotes the shell expands $400 and runs `make test`, mangling the relay copy
        # and inviting the permission prompt that --text exists to avoid.
        self.assertIn("squad relay add --to work --kind K --text='TEXT'", self.text)
        self.assertIn("'\\''", self.text)
        self.assertNotIn('--text "', self.text)

    def test_the_ack_line_is_the_cue_to_end_the_turn(self):
        self.assertIn('`squad relay ack ID` answers that your message is written', self.text)

    def test_the_role_file_points_at_no_private_place(self):
        # It becomes a system prompt: nothing in it may point at a private place.
        self.assertNotRegex(self.text, r'/home/|https?://|#\d+')

    def test_there_is_one_rule_text(self):
        self.assertFalse((PLUGIN / 'docs/board-chat.md').exists())
        for skill in ('project-manager', 'plan', 'retro'):
            text = (PLUGIN / 'skills' / skill / 'SKILL.md').read_text()
            self.assertIn('docs/roles/pm-management.md', text, skill)
            self.assertNotIn('board-chat', text, skill)

    def test_check_repo_catches_bare_board_chat_commands_and_the_display_hook(self):
        import subprocess
        import sys
        probe = ROOT / 'docs/zz-probe.md'
        try:
            for text in ('Run board-chat on to hide.', 'board-chat status', 'The MessageDisplay hook.'):
                probe.write_text(text + '\n')
                out = subprocess.run([sys.executable, str(ROOT / 'tools/check-repo.py')], cwd=str(ROOT),
                                     text=True, capture_output=True)
                self.assertNotEqual(out.returncode, 0, text)
                self.assertIn('zz-probe.md: names', out.stdout + out.stderr, text)
        finally:
            probe.unlink()


if __name__ == '__main__':
    unittest.main()
