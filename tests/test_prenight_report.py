"""prenight_report: morning comparison, big-miss detection and calibration (no network, no live ledgers)."""
import datetime as dt, json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import prenight_report as p  # noqa: E402


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        p.EXP_DIR = self.tmp
        self.logged = []
        p.ticket_stats = lambda s, e, names=None: {"lane_verified": {"headless": 40, "gemini": 1}, "attempts": 0}
        p.gh_prs = lambda s, e: {"opened": 10, "merged": 2}
        p.uptime_pct = lambda s, e: 80.0
        p.log_miss = lambda day, text, kind: (self.logged.append(text), f"L-{9000 + len(self.logged)}")[1]
        exp = {"date": "2026-12-04", "window_start": "2026-12-04T21:15-05:00", "window_end": "2026-12-05T06:00-05:00",
               "lanes": {"headless": {"expected_verified": 100}, "gemini": {"expected_verified": 8}, "cloud": {"expected_verified": 2}},
               "prs": {"expected_opened": 12, "expected_merged": 10}, "uptime": {"expected_pct": 95},
               "key_items": [{"name": "gemini min", "check": {"type": "lane_verified_min", "lane": "gemini", "min": 5}}]}
        (self.tmp / "2026-12-04.json").write_text(json.dumps(exp))
        self.now = dt.datetime(2026, 12, 5, 6, 30, tzinfo=p.ET)

    def test_misses_logged_once_and_calibrated(self):
        res = p.compare(dt.date(2026, 12, 4), learn=True, now=self.now)
        # headless 40/100, gemini 1/8, merged 2/10, uptime 80 vs 95, key item -> 5 misses; cloud 0/2 is below the size floor
        self.assertEqual(len(res["misses"]), 5)
        self.assertEqual(len(res["learning_ids"]), 5)
        again = p.compare(dt.date(2026, 12, 4), learn=True, now=self.now)
        self.assertEqual(len(self.logged), 5, "a second morning run must not log the same misses again")
        self.assertEqual(again["learning_ids"], res["learning_ids"])
        cal = json.loads((self.tmp / "calibration.json").read_text())
        self.assertLess(cal["lane_ratio"]["headless"], 1.0)
        self.assertLess(cal["pr_ratio"], 1.0)

    def test_lines_render_without_expectations(self):
        lines = p.compare_lines(dt.datetime(2026, 12, 1, 6, 30, tzinfo=p.ET))
        self.assertIn("No pre-night expectations", lines[0])


if __name__ == "__main__":
    unittest.main()
