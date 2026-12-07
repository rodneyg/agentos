"""t1151u: clean Ashby roles from the ATS sweep must go to the Dots captcha lane even when Codex is open."""
import datetime as dt
import unittest
from _rt import Base


class AshbyToDots(Base):
    def test_routes_ashby_only(self):
        import ats_board_sweep as s
        s.Q = self.queue
        good = [
            {"company": "Vetcove", "title": "Staff Engineer", "url": "https://jobs.ashbyhq.com/vetcove/abc", "source": "ashby public board API"},
            {"company": "DoorDash", "title": "Staff Engineer", "url": "https://job-boards.greenhouse.io/doordashusa/jobs/1", "source": "greenhouse public board API"},
        ]
        n = s.to_dots_captcha(good, path=self.queue / "handoffs" / "ashby-captcha.tsv")
        self.assertEqual(n, 1)
        import apply_stager as a
        rows = a._read_tsv(self.queue / "handoffs" / "ashby-captcha.tsv")
        self.assertEqual(len(rows), 1)
        self.assertIn("ashbyhq.com", rows[0]["url"])
        self.assertEqual(rows[0]["status"], "pending")
        self.assertEqual(s.to_dots_captcha(good, path=self.queue / "handoffs" / "ashby-captcha.tsv"), 0)


if __name__ == "__main__":
    unittest.main()
