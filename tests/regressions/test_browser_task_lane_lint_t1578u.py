"""Incident: Nov 27 2026 (Rodney t1578u). Capability routing audit: a ticket that needs a
browser (signed-in agent profile, browser-parallel, withProfileTab) can be staged LANE=headless
and the dispatcher will launch it on a lane that cannot drive a browser. The t1576u screen-lane
lint already stops screen/GUI work from landing on headless; this extends the same dispatcher
lint (stage_lint, run on every candidate) so browser-requiring work also cannot land on a
headless, cloud, gemini, or claude lane. Boilerplate such as "never use everyday Chrome" is
not a browser requirement.
"""
import tempfile
import unittest
from pathlib import Path
from _rt import run
import stage_lint

TASK_BROWSER = (
    "# T-123 Browser post\n"
    "Board row: T-123\n\n"
    "Requires: browser\n"
    "Must use browser-parallel with withProfileTab from bp_browser.mjs.\n"
)

TASK_PLAIN = (
    "# T-123 Open a PR\n"
    "Board row: T-123\n\n"
    "Open a PR. Do not use the screen or computer use.\n"
    "Never use Rodney's everyday Chrome.\n"
)


class BrowserTaskLaneLint(unittest.TestCase):
    def _folder(self, tmp, lane, task):
        root = Path(tmp)
        d = root / "T-123-example"
        d.mkdir()
        (root / "headless").mkdir(exist_ok=True)
        (root / "cloud").mkdir(exist_ok=True)
        (d / "TASK.md").write_text(task)
        (d / "APPROVED").write_text("Approved by: A\nApproved at: 2026-11-27 08:10\nBoard row: T-123\n")
        (d / "LANE").write_text(lane + "\n")
        v = d / "VERIFY.sh"
        v.write_text("#!/bin/sh\nexit 0\n")
        v.chmod(0o755)
        return d

    def _browser_issue(self, issues):
        return [x for x in issues if "needs a browser" in x]

    def test_browser_task_on_headless_is_rejected(self):
        for lane in ("headless", "claude", "gemini", "cloud"):
            with tempfile.TemporaryDirectory() as tmp:
                d = self._folder(tmp, lane, TASK_BROWSER)
                self.assertTrue(self._browser_issue(stage_lint.lint(d, Path(tmp))), lane)

    def test_browser_task_on_browser_parallel_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "browser-parallel", TASK_BROWSER)
            self.assertFalse(self._browser_issue(stage_lint.lint(d, Path(tmp))))

    def test_browser_task_on_screen_lane_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "screen", TASK_BROWSER)
            self.assertFalse(self._browser_issue(stage_lint.lint(d, Path(tmp))))

    def test_requires_browser_marker_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "headless", TASK_PLAIN)
            self.assertFalse(self._browser_issue(stage_lint.lint(d, Path(tmp))))
            (d / "REQUIRES_BROWSER").write_text("1\n")
            self.assertTrue(self._browser_issue(stage_lint.lint(d, Path(tmp))))

    def test_everyday_chrome_boilerplate_is_not_a_browser_requirement(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "headless", TASK_PLAIN)
            self.assertFalse(self._browser_issue(stage_lint.lint(d, Path(tmp))))
            # And the existing screen lint must not fire either.
            self.assertFalse([x for x in stage_lint.lint(d, Path(tmp)) if "needs the real screen" in x])


if __name__ == "__main__":
    run()
