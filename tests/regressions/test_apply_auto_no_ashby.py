"""t1151u: apply-auto T-12196/97/98 hit reCAPTCHA on 14/14 Ashby forms and applied 0 on Codex.
Ashby roles must route to the Dots captcha lane, never a headless apply-auto batch."""
import datetime as dt
import unittest
from _rt import Base


class NoAshbyHeadless(Base):
    def test_partition_and_route(self):
        import apply_stager as a
        ash = {"company": "Vetcove", "title": "Staff Engineer", "url": "https://jobs.ashbyhq.com/vetcove/abc-123", "source_task": "T-1"}
        gh = {"company": "DoorDash", "title": "Staff Engineer", "url": "https://job-boards.greenhouse.io/doordashusa/jobs/1"}
        self.assertFalse(a.headless_submittable(ash))
        self.assertTrue(a.headless_submittable(gh))
        when = dt.datetime(2026, 11, 23, 6, 30)
        self.assertEqual(a.route_to_dots(self.queue, [ash], when), 1)
        self.assertEqual(a.route_to_dots(self.queue, [ash], when), 0)  # no duplicate rows
        rows = a._read_tsv(self.queue / "handoffs" / "ashby-captcha.tsv")
        self.assertEqual(rows[0]["status"], "pending")
        self.assertTrue(rows[0]["url"].endswith("/application"))


if __name__ == "__main__":
    unittest.main()
