"""Incident class: Nov 25 Claude econ-decline jobs exited 75 because
claude_machine_guard cap and the window supervisor cap disagreed, and
dispatch_pass.claude_cap defaulted to 2 while the guard defaulted to 3.
Guard: both dispatch and the supervisor read claude_machine_guard.effective_cap
(default 3, strained 2).
"""
from _rt import Base, AQ, run
import claude_machine_guard as cmg


class ClaudeCapSourceOfTruth(Base):
    def test_defaults_are_three_unless_strained(self):
        self.assertEqual(cmg.DEFAULT_CAP, 3)
        self.assertEqual(cmg.STRAINED_CAP, 2)
        self.assertEqual(cmg.effective_cap(self.queue, strained=False), 3)
        self.assertEqual(cmg.effective_cap(self.queue, strained=True), 2)

    def test_file_and_env_are_honored(self):
        (self.queue / "CLAUDE_CAP").write_text("4\n")
        self.assertEqual(cmg.configured_cap(self.queue, strained=False), 4)
        self.assertEqual(cmg.configured_cap(self.queue, strained=True), 2)

    def test_dispatch_and_supervisor_call_effective_cap(self):
        dp = (AQ / "dispatch_pass.py").read_text()
        sv = (AQ / "tools" / "claude_window_supervisor.py").read_text()
        self.assertIn("effective_cap", dp)
        self.assertIn("effective_cap", sv)
        # Old default of 2 must not remain as the fallback.
        self.assertNotIn("return int(digits) if digits else 2", dp)
        self.assertIn("return 3", dp)
