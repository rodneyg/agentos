"""Incident: Nov 26 2026 10:01 PM ET to Nov 27 8:35 AM ET (Rodney t1576u). The Do What You Want screen-control ticket
T-99484123229958600 said "Every GUI run MUST go through screen.sh" and asked for a real screen-control proof, but it was
staged LANE=headless. The headless runner forbids GUI use, so it ended BLOCKED and the real test never ran, while the
dispatcher launched it anyway. Fix: stage_lint (run by the dispatcher on every candidate) rejects a screen-requiring task
on any lane except screen.
"""
import tempfile
import unittest
from pathlib import Path
from _rt import run
import stage_lint

TASK_SCREEN = (
    "# T-123 Screen test\n"
    "Board row: T-123\n\n"
    "Every GUI run MUST go through the single screen queue: screen.sh <task-dir> --cmd x.\n"
    "Run the real screen-control test.\n"
)


class ScreenLaneLint(unittest.TestCase):
    def _folder(self, root, lane, task):
        d = Path(root) / "T-123-example"
        d.mkdir()
        (Path(root) / "headless").mkdir(exist_ok=True)
        (Path(root) / "cloud").mkdir(exist_ok=True)
        (d / "TASK.md").write_text(task)
        (d / "APPROVED").write_text("Approved by: A\nApproved at: 2026-11-27 08:10\nBoard row: T-123\n")
        (d / "LANE").write_text(lane + "\n")
        v = d / "VERIFY.sh"
        v.write_text("#!/bin/sh\nexit 0\n")
        v.chmod(0o755)
        return d

    def _screen_issue(self, issues):
        return [x for x in issues if "needs the real screen" in x]

    def test_screen_task_on_headless_is_rejected(self):
        for lane in ("headless", "claude", "gemini", "cloud"):
            with tempfile.TemporaryDirectory() as tmp:
                d = self._folder(tmp, lane, TASK_SCREEN)
                self.assertTrue(self._screen_issue(stage_lint.lint(d, Path(tmp))), lane)

    def test_screen_task_on_screen_lane_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "screen", TASK_SCREEN)
            self.assertFalse(self._screen_issue(stage_lint.lint(d, Path(tmp))))

    def test_requires_screen_marker_file_and_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "headless", "Board row: T-123\nplain code task\n")
            self.assertFalse(self._screen_issue(stage_lint.lint(d, Path(tmp))))
            (d / "REQUIRES_SCREEN").write_text("1\n")
            self.assertTrue(self._screen_issue(stage_lint.lint(d, Path(tmp))))
            (d / "REQUIRES_SCREEN").unlink()
            (d / "TASK.md").write_text("Board row: T-123\nRequires: screen\n")
            self.assertTrue(self._screen_issue(stage_lint.lint(d, Path(tmp))))

    def test_ordinary_headless_task_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "headless", "Board row: T-123\nOpen a PR. Do not use the screen or computer use.\n")
            self.assertFalse(self._screen_issue(stage_lint.lint(d, Path(tmp))))


if __name__ == "__main__":
    run()
