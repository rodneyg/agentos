"""Incident: Nov 26 2026 (t1553u overnight readiness).
claude_feed minted 80 to 139 rounds per supply-decline theme in one day (for example
econ-decline-claude-conversion-analysis-20261126-r139). 81 of 152 ready tasks were these repeat
rounds, which is the repetitive filler Rodney ruled out.
Fix: DECLINE_ROUNDS_PER_DAY cap per theme per day, counting rounds already in ready, next-queue,
home, parked, held and canceled. DECLINE_ROUNDS_PER_DAY=0 disables it.
"""
import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from _rt import run
import claude_feed as cf


class DeclineRoundCap(unittest.TestCase):
    def setUp(self):
        os.environ.pop("DECLINE_ROUNDS_PER_DAY", None)
        self.now = dt.datetime(2026, 11, 26, 21, 0).astimezone()
        self.day = self.now.strftime("%Y%m%d")
        self.keys = [k for k, _t, _g in cf.DECLINE_THEMES]

    def tearDown(self):
        os.environ.pop("DECLINE_ROUNDS_PER_DAY", None)

    def test_empty_day_caps_each_theme(self):
        items = cf._supply_decline_catalog(set(), 100000, now=self.now)
        per = {k: sum(1 for i in items if i["slug"].startswith(f"econ-decline-claude-{k}-{self.day}-r")) for k in self.keys}
        self.assertTrue(all(n == cf.DECLINE_ROUNDS_PER_DAY for n in per.values()), per)

    def test_theme_at_cap_stops_others_flow(self):
        have = {f"econ-decline-claude-product-improve-vouch-{self.day}-r{i:02d}" for i in range(1, 90)}
        items = cf._supply_decline_catalog(have, 100000, now=self.now)
        self.assertFalse(any("-product-improve-vouch-" in i["slug"] for i in items))
        self.assertTrue(any("-conversion-analysis-" in i["slug"] for i in items))
        nxt = cf._supply_decline_catalog(have, 100000, now=self.now + dt.timedelta(days=1))
        self.assertTrue(any("-product-improve-vouch-" in i["slug"] for i in nxt))

    def test_parked_rounds_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = Path(tmp)
            (q / "parked").mkdir()
            (q / "dispatch").mkdir()
            for i in range(1, cf.DECLINE_ROUNDS_PER_DAY + 1):
                (q / "parked" / f"T-{1000+i}-econ-decline-claude-conversion-analysis-{self.day}-r{i:02d}").mkdir()
            items = cf._supply_decline_catalog(set(), 100000, now=self.now, queue=q)
            self.assertFalse(any("-conversion-analysis-" in i["slug"] for i in items))

    def test_zero_disables(self):
        os.environ["DECLINE_ROUNDS_PER_DAY"] = "0"
        items = cf._supply_decline_catalog(set(), 3000, now=self.now)
        self.assertEqual(len(items), 100)


if __name__ == "__main__":
    run()
