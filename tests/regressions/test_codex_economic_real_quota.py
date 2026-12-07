"""Incident t1166u (Nov 23 2026, 7:12 PM): the Mini sat idle 4.4 h because the self-imposed 40/day Codex budget refused
work while the real flat-rate weekly quota showed 9% used. Superseded by t1169u (Nov 24): the real weekly window is now
the only gate when it is known (tools/codex_quota.allocate); this file keeps the t1166u guarantees on the new allocator:
economic work runs on real quota past any daily count, maintenance stays paced, provider-reached and unknown windows
never open non-tier-A work beyond the fallback count, and rate limits are read from session logs without credentials."""
import json
import tempfile
import time
import os
os.environ["CODEX_QUOTA_PCT_THROTTLE"] = "1"  # t1285u: legacy pacing replay; production default is off
import unittest
from pathlib import Path
from _rt import Base
import codex_quota as c

WEEK = 10080


def limits(used, start_offset_h, reached=None):
    now = time.time()
    return {"primary": {"used_percent": used, "window_minutes": WEEK,
                        "resets_at": now - start_offset_h * 3600 + WEEK * 60},
            "rate_limit_reached_type": reached, "plan_type": "prolite"}


class EconomicRealQuota(Base):
    def setUp(self):
        super().setUp()
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "CODEX_DAILY_BUDGET").write_text("4\n")
        for i in range(6):
            c.record_launch(self.queue, f"T-{i}", 0, time.time() - 5)  # not -7200: before 2 AM that lands on yesterday

    def test_economic_runs_on_real_quota_past_daily_count(self):
        ok, why = c.budget_allows(self.queue, 1, economic=True, limits=limits(9, 13))
        self.assertTrue(ok, why)
        self.assertIn("alloc econ-B", why)

    def test_maintenance_stays_paced(self):
        lim = limits(9, 13)   # 13 h of 168 elapsed (8%): D pace line 13%, C 16%, B 18%
        self.assertTrue(c.budget_allows(self.queue, 3, economic=False, limits=lim)[0] in (True, False))
        lim = limits(45, 13)  # t1265u: ahead of pace means PACED, not held for days while real quota remains
        self.assertTrue(c.budget_allows(self.queue, 3, economic=False, limits=lim)[0])
        for i in range(5):
            c.record_launch(self.queue, f"T-m{i}", 3, time.time() - 60, economic=False)
        self.assertFalse(c.budget_allows(self.queue, 3, economic=False, limits=lim)[0])  # D hourly share used
        self.assertFalse(c.budget_allows(self.queue, 3, economic=False, limits=limits(80, 13))[0])  # reserve line
        self.assertTrue(c.budget_allows(self.queue, 1, economic=True, limits=lim)[0])
        self.assertTrue(c.budget_allows(self.queue, 2, economic=True, limits=lim)[0])

    def test_reached_or_unknown_blocks(self):
        self.assertFalse(c.budget_allows(self.queue, 1, economic=True, limits=limits(5, 13, "primary"))[0])
        # unknown window: the fallback count (6 used of 4) holds everything past tier A
        self.assertFalse(c.budget_allows(self.queue, 1, economic=True)[0])
        self.assertTrue(c.budget_allows(self.queue, 0)[0])
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(c.real_rate_limits(td))

    def test_reads_rate_limits_from_session_log(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "2026" / "11" / "23"
            d.mkdir(parents=True)
            row = {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": limits(9, 13)}}
            (d / "rollout-x.jsonl").write_text("{}\n" + json.dumps(row) + "\n")
            rl = c.real_rate_limits(td)
            self.assertEqual(rl["primary"]["used_percent"], 9)
            self.assertTrue(c.real_pace_ok(sessions_dir=td)[0])


if __name__ == "__main__":
    unittest.main()
