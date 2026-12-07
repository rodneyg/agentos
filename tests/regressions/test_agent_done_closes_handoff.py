#!/usr/bin/env python3
"""Regression (t1140u part 7, Nov 22 2026): an agent's "DONE T-NNNN" report must close its handoff.

Instinct replied "DONE T-11705. 6 submitted, 2 skipped" at 08:10 ET. auto-answer escalated it as an uncovered
question, the handoff folder never got RESULT.md, and apply_stager reported "open: T-11705..." for 3 hours,
so no new Instinct application batch went out.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path.home() / "agent-queue" / "tools"))
import agent_auto_answer as aa  # noqa: E402

MSG = "DONE T-11705. 6 submitted, 2 skipped. Submitted, all times ET: Guidewire, AI Engineer: 7:53 AM."


class DoneCloses(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.q = Path(self.td.name) / "q"
        self.home = Path(self.td.name) / "home"
        (self.q / "dispatch").mkdir(parents=True)
        self.folder = self.home / "T-11705-handoff-instinct-apply-1122-t1140"
        self.folder.mkdir(parents=True)
        (self.folder / "SENT.txt").write_text("SENT")

    def tearDown(self):
        self.td.cleanup()

    def test_done_report_writes_result(self):
        self.assertEqual(aa.close_done_report(self.q, MSG, who="instinct", home=self.home), "T-11705")
        text = (self.folder / "RESULT.md").read_text()
        self.assertTrue(text.startswith("STATUS: SUCCESS"))
        self.assertIn("6 submitted", text)
        self.assertEqual(aa.close_done_report(self.q, MSG, who="instinct", home=self.home), "")

    def test_tick_closes_instead_of_escalating(self):
        orig_home = Path.home
        aa.Path.home = staticmethod(lambda: self.home)
        try:
            res = aa.tick(self.q, send=False, reader=lambda h, lb: [{"rowid": "r1", "text": MSG, "who": "instinct"}],
                          handles={"instinct": "+1"})
        finally:
            aa.Path.home = orig_home
        self.assertEqual(res["escalated"], [])
        self.assertEqual(res.get("closed"), ["T-11705"])
        self.assertTrue((self.folder / "RESULT.md").exists())

    def test_non_done_text_untouched(self):
        self.assertEqual(aa.close_done_report(self.q, "Should I apply to Acme?", home=self.home), "")
        self.assertFalse((self.folder / "RESULT.md").exists())


if __name__ == "__main__":
    unittest.main()
