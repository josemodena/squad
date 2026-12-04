"""The labelled-message rule: one text, in the management role file (Claude Code).

Board chat held the rule in its own file and enforced it with hooks. The
hooks are gone; the rule's labels, questions and forms live in the
management role file, which the launcher passes as part of that session's
system prompt, and the skills that need the rule cite that file.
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

    def test_the_role_file_points_at_no_private_place(self):
        # It becomes a system prompt: nothing in it may point at a private place.
        self.assertNotRegex(self.text, r'/home/|https?://')

    def test_there_is_one_rule_text(self):
        self.assertFalse((PLUGIN / 'docs/board-chat.md').exists())
        for skill in ('project-manager', 'plan', 'retro'):
            text = (PLUGIN / 'skills' / skill / 'SKILL.md').read_text()
            self.assertIn('docs/roles/pm-management.md', text, skill)
            self.assertNotIn('board-chat', text, skill)


if __name__ == '__main__':
    unittest.main()
