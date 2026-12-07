import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import presend_lint


class PresendLintTests(unittest.TestCase):
    def test_duplicate_handles_case_insensitive(self):
        self.assertTrue(presend_lint.lint("Hi @Alex and @alex", "x"))

    def test_x_reply_target_handle(self):
        self.assertIn("X reply contains its target handle", presend_lint.lint("Thanks @alex", "x", reply=True, target_handle="@Alex"))

    def test_x_reply_missing_target_checks_leading_mention(self):
        self.assertTrue(presend_lint.lint("@alex thanks for the note", "x", reply=True))

    def test_name_opener(self):
        self.assertTrue(presend_lint.lint("Ryan, thanks for this", "email"))
        self.assertTrue(presend_lint.lint("Ryan. I agree", "email"))

    def test_self_intro_and_unicode_dashes(self):
        for text in ("It's Rodney, checking in", "word—word", "word–word"):
            self.assertTrue(presend_lint.lint(text, "sms"))

    def test_greeting_name(self):
        for text in ("Hey Ryan, how are you?", "Good morning Ryan"):
            self.assertIn("message opens with a greeting plus a name", presend_lint.lint(text, "linkedin"))

    def test_bare_or_generic_greeting_passes(self):
        for text in ("Hey,\n\nHappy Holidays! Hope you're well.", "Hello,\n\nquick one", "Hi there,\n\nquick one"):
            self.assertEqual([], presend_lint.lint(text, "email"))
        self.assertTrue(presend_lint.lint("hey Ryan, quick one", "email"))

    def test_clean_copy_passes_and_channel_validated(self):
        self.assertEqual([], presend_lint.lint("I saw your recent launch and had a question.", "email"))
        with self.assertRaises(ValueError):
            presend_lint.lint("hello", "telegram")


if __name__ == "__main__":
    unittest.main()
