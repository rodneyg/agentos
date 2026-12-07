"""Nov 25 2026: refill recovery, funding-news careers sourcing, a11y ZERO hold, and apply_stager CAPTCHA routing."""
from __future__ import annotations

import datetime as dt
import json
import os
import time
from zoneinfo import ZoneInfo

from _rt import Base, dispatch_harness, make_task, run

import apply_stager as ap
import claude_feed as cf
import headless_guard as hg
import outreach_stager as osg

ET = ZoneInfo("America/Detroit")


class RefillRecovery1125(Base):
    def test_supply_decline_ignores_held_and_stale_home_dirs_and_has_funding_news(self):
        for base in (
            "econ-decline-funding-news-careers",
            "econ-decline-qualified-lead-discovery",
            "econ-decline-qualifying-job-discovery",
            "econ-decline-conversion-analysis",
            "econ-decline-product-verify-vouch",
            "econ-decline-product-verify-safedose",
            "econ-decline-product-verify-phantom",
            "econ-decline-independent-verification",
            "econ-decline-acquisition-prep",
            "econ-decline-market-research",
        ):
            d = self.home / f"T-17000-{base}-1125-0900-01"
            d.mkdir(parents=True, exist_ok=True)
            (d / "HOLD").write_text("claude-window\n")
        stale = self.home / "T-16000-econ-decline-market-research-1125-0100-01"
        stale.mkdir(parents=True, exist_ok=True)
        old = time.time() - 10 * 3600
        os.utime(stale, (old, old))

        cands = hg._supply_decline_candidates(self.queue, {"by_slug": {}}, {}, want=8, home=self.home)
        slugs = [c["slug"] for c in cands]
        self.assertGreaterEqual(len(cands), 8, slugs)
        self.assertTrue(any("econ-decline-funding-news-careers" in s for s in slugs), slugs)

    def test_claude_feed_continues_past_r49_and_has_funding_news(self):
        # Round-counter logic only; t1553u's per-day round cap is covered by test_decline_round_cap.py.
        os.environ["DECLINE_ROUNDS_PER_DAY"] = "0"
        self.addCleanup(os.environ.pop, "DECLINE_ROUNDS_PER_DAY", None)
        now = dt.datetime(2026, 11, 25, 17, 15, tzinfo=ET)
        day = now.strftime("%Y%m%d")
        have = set()
        for r in range(1, 50):
            for key, _, _ in cf.DECLINE_THEMES:
                have.add(f"econ-decline-claude-{key}-{day}-r{r:02d}")
        items = cf._supply_decline_catalog(have, want_minutes=120, now=now)
        self.assertGreaterEqual(len(items), 4, items)
        self.assertTrue(any(i["slug"].endswith("-r50") for i in items), [i["slug"] for i in items])
        self.assertTrue(any("funding-news-careers" in i["slug"] for i in items), [i["slug"] for i in items])

    def test_a11y_zero_stops_outreach_stager_and_parks_dispatch(self):
        (self.queue / "state").mkdir(parents=True, exist_ok=True)
        (self.queue / "state" / "yield-flags.json").write_text(
            json.dumps({"updated": dt.datetime(2026, 11, 25, 12, 0, tzinfo=ET).timestamp(), "flags": [{"kind": "outreach", "source": "a11y-audit", "state": "ZERO"}]})
        )
        res = osg.stage(self.queue, self.home, when=dt.datetime(2026, 11, 25, 12, 0, tzinfo=ET), dry_run=True)
        self.assertEqual(res["action"], "skip", res)
        self.assertIn("ZERO", res["reason"])

        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        f = make_task(self.queue / "ready", "T-19001", "ada-outreach-send-1125-1200", lane="headless")
        mod.dispatch()
        self.assertEqual(launched, [], launched)
        self.assertTrue((f / "HOLD").is_file(), "paused a11y outreach ticket should get HOLD instead of launching")

    def test_apply_stager_accepts_funding_news_and_routes_icims_workday(self):
        self.assertRegex("T-19002-econ-decline-funding-news-careers-1125-1730-01", ap.SRC_NAME)
        self.assertFalse(ap.headless_submittable({"url": "https://careers.icims.com/jobs/123/apply"}))
        self.assertFalse(ap.headless_submittable({"url": "https://acme.wd5.myworkdayjobs.com/en-US/job/1"}))
        self.assertTrue(ap.headless_submittable({"url": "https://job-boards.greenhouse.io/acme/jobs/123"}))


if __name__ == "__main__":
    run()
