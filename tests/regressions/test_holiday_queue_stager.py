"""COS-90 Part D: Holiday non-outreach queue staging & forecast tests for Thu Nov 26 - Sun Nov 29."""
import datetime as dt
import json
from pathlib import Path

from _rt import Base, run
import holiday_queue_stager as hqs
import stage_lint


class HolidayQueueStager(Base):
    def test_stages_all_4_days_all_agents_all_7_work_types_idempotently(self):
        res1 = hqs.stage_holiday_queue(self.queue, dry_run=False, alloc_fn=lambda n: list(range(99100, 99100 + n)))
        self.assertGreaterEqual(len(res1["staged"]), 40)
        fc = res1["forecast"]
        self.assertEqual(fc["outreach_sends_scheduled"], 0)
        # All 4 days populated
        for day in hqs.HOLIDAY_DAYS:
            self.assertGreaterEqual(fc["days"][day]["total"], 11, day)
            for ag in ("codex", "claude", "instinct", "dots"):
                self.assertGreaterEqual(fc["days"][day]["by_agent"].get(ag, 0), 2, (day, ag))
        # Gemini staged on Sat-Sun after quota reset
        self.assertGreaterEqual(fc["days"]["2026-11-28"]["by_agent"].get("gemini", 0), 2)
        self.assertGreaterEqual(fc["days"]["2026-11-29"]["by_agent"].get("gemini", 0), 2)
        # All 7 work types present
        for wt in hqs.WORK_TYPES:
            self.assertGreaterEqual(fc["by_work_type"].get(wt, 0), 4, wt)

        # Every staged folder has NOT_BEFORE >= 2026-11-26, NB_HARD, passes stage_lint, and contains no local paths in HANDOFF_ALT
        import handoff_runner as hr
        for folder in (self.queue / "ready").iterdir():
            self.assertTrue((folder / "NB_HARD").is_file())
            nb = (folder / "NOT_BEFORE").read_text().strip()
            self.assertTrue(nb.startswith(("2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29")), nb)
            self.assertEqual(stage_lint.lint(folder, self.queue), [], folder.name)
            if (folder / "HANDOFF_ALT.json").is_file():
                alt = json.loads((folder / "HANDOFF_ALT.json").read_text())
                self.assertFalse(hr.LOCAL_PATH_RE.search(alt["body"]), alt["body"])

        # Idempotent second run stages 0 duplicates
        res2 = hqs.stage_holiday_queue(self.queue, dry_run=False, alloc_fn=lambda n: list(range(99200, 99200 + n)))
        self.assertEqual(res2["staged"], [])
        self.assertEqual(len(res2["skipped_existing"]), len(res1["staged"]))


    def test_holiday_tasks_respect_not_before_in_claude_supervisor_and_feed(self):
        import os
        import claude_feed as cf
        import claude_window_supervisor as cws
        hqs.stage_holiday_queue(self.queue, dry_run=False, alloc_fn=lambda n: list(range(99300, 99300 + n)))
        prev = os.environ.get("AQ_NOW")
        try:
            os.environ["AQ_NOW"] = "2026-11-25T11:00:00-05:00"
            self.assertEqual(cf.ready_minutes(self.queue)[0], 0, "future holiday tasks must not count on Wed")
            self.assertEqual(cws.discover(self.queue, set()), [], "cws must not launch Thu-Sun tasks on Wed")
            os.environ["AQ_NOW"] = "2026-11-26T09:00:00-05:00"
            self.assertGreater(cf.ready_minutes(self.queue)[0], 0, "Thu holiday tasks must unlock on Thu")
        finally:
            if prev is None:
                os.environ.pop("AQ_NOW", None)
            else:
                os.environ["AQ_NOW"] = prev

if __name__ == "__main__":
    run()
