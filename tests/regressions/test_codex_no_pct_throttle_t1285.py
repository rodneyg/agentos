"""t1285u (Rodney, Nov 25 2026 9:33 AM ET): "don't worry about codex quota, it has weird calculations, right now it's at
40%, it was higher than that yesterday". Codex is never held on the weekly percentage reading or a self-imposed count;
normal dispatcher concurrency applies, and it backs off only on a real provider error (429 / usage-limit)."""
import datetime as dt
import os
import time
import unittest
from _rt import Base
import codex_quota as c

WEEK = 10080


def lim(used, hours_elapsed, now, reached=None):
    return {"primary": {"used_percent": used, "window_minutes": WEEK, "resets_at": now - hours_elapsed * 3600 + WEEK * 60},
            "rate_limit_reached_type": reached, "_seen_mtime": now}


class NoPctThrottle(Base):
    def setUp(self):
        super().setUp()
        os.environ.pop("CODEX_QUOTA_PCT_THROTTLE", None)
        (self.queue / "state").mkdir(exist_ok=True)

    def test_every_class_open_at_any_reading(self):
        now = time.time()
        for i in range(200):  # a heavy hour plus a heavy day: no count or rate hold
            c.record_launch(self.queue, f"T-{i}", 3, now - 3000 + i, economic=False)
        for used in (40, 59, 89, 97):
            for rank, econ in ((0, False), (1, True), (2, True), (1, False), (2, False), (3, False)):
                ok, why = c.budget_allows(self.queue, rank, economic=econ, limits=lim(used, 50, now), now=now)
                self.assertTrue(ok, (used, rank, econ, why))
                self.assertNotIn("rate-paced", why)
                self.assertNotIn("reserve", why)

    def test_unknown_reading_is_open(self):
        for i in range(100):
            c.record_launch(self.queue, f"T-{i}", 2)
        ok, why = c.budget_allows(self.queue, 3, economic=False, limits=None)
        self.assertTrue(ok, why)

    def test_backs_off_on_real_provider_error(self):
        now = time.time()
        ok, why = c.budget_allows(self.queue, 1, economic=True, limits=lim(40, 50, now, reached="primary"), now=now)
        self.assertFalse(ok)
        self.assertIn("provider", why)
        # a 429 / "You've hit your usage limit" in a run log writes the flag; every class then waits for its reset
        reset = dt.datetime.now(c.ET) + dt.timedelta(hours=2)
        c.write_flag(self.queue, reset, "You've hit your usage limit", source="test")
        ok, why = c.budget_allows(self.queue, 0, limits=lim(40, 50, now), now=now)
        self.assertFalse(ok, why)
        self.assertIn("usage limit", why)
        ok, why = c.budget_allows(self.queue, 2, limits=None)
        self.assertFalse(ok, why)

    def test_limit_detection_usage_and_429(self):
        self.assertTrue(c.hits_limit("You've hit your usage limit. Try again at Nov 25th, 2026 12:37 PM"))
        self.assertTrue(c.hits_limit("ERROR: stream error: unexpected status 429 Too Many Requests"))
        self.assertTrue(c.hits_limit("[2026-11-25T14:00:01] stream error: unexpected status 429 Too Many Requests: rate limited"))
        self.assertFalse(c.hits_limit("Added retry handling for HTTP 429 responses in the client."))


    def test_guard_generation_not_skipped_on_daily_count(self):
        """t1285u live finding: headless-guard-generate-codex-budget-skip fired on the daily launch count."""
        import headless_guard as hg
        for i in range(120):
            c.record_launch(self.queue, f"T-{i}", 2, time.time())
        self.assertFalse(hg._codex_budget_spent(self.queue))
        c.write_flag(self.queue, c.now_et() + dt.timedelta(minutes=30), "429 Too Many Requests", source="test")
        self.assertTrue(hg._codex_budget_spent(self.queue))


if __name__ == "__main__":
    unittest.main()
