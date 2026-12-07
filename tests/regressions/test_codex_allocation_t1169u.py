"""Incident t1169u (Nov 23-24 2026): a 7 PM-midnight burst took the weekly Codex window from 9% to 26%; then the even-pace
line and the 40/day count held almost everything from 00:15 to 08:55 ET (headless 0-4 of 20 live, 79% of the night under
the work floor) while 69% of the week remained. The count read 44 and later 133 "against 40" because it counted every
launch attempt (all tiers and .aN retries) that the economic exceptions allowed, and labeled them all tier-A.
Fix: codex_quota.allocate spends the real weekly window as a rate (remaining quota / remaining hours), economic A/B up to
a moving ceiling that keeps 0.25%/h for the rest of the week, a 12% recovery reserve, non-economic work under pace lines,
the daily count only as a fallback when the window is unknown."""
import time
import os
os.environ["CODEX_QUOTA_PCT_THROTTLE"] = "1"  # t1285u: legacy pacing replay; production default is off
import unittest
from _rt import Base
import codex_quota as c

WEEK = 10080


def lim(used, hours_elapsed, now, reached=None):
    return {"primary": {"used_percent": used, "window_minutes": WEEK, "resets_at": now - hours_elapsed * 3600 + WEEK * 60},
            "rate_limit_reached_type": reached, "_seen_mtime": now}


class Allocation(Base):
    def setUp(self):
        super().setUp()
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "CODEX_DAILY_BUDGET").write_text("40\n")

    def test_incident_replay_133_of_40_still_runs_economic(self):
        now = time.time()
        for i in range(133):
            c.record_launch(self.queue, f"T-{i}", 2, now - 8 * 3600 + i * 60)
        l = lim(31, 27, now)  # Nov 24 08:55 ET: 31% used, 27 h into the window
        self.assertTrue(c.budget_allows(self.queue, 1, economic=True, limits=l, now=now)[0])
        self.assertTrue(c.budget_allows(self.queue, 2, economic=True, limits=l, now=now)[0])
        self.assertTrue(c.budget_allows(self.queue, 0, limits=l, now=now)[0])
        ok, why = c.budget_allows(self.queue, 3, economic=False, limits=l, now=now)
        self.assertTrue(ok, why)  # maintenance runs on its small rate share while workers are free
        self.assertNotIn("tier-A launches over budget", why)
        for i in range(5):
            c.record_launch(self.queue, f"T-d{i}", 3, now - 60, economic=False)
        self.assertFalse(c.budget_allows(self.queue, 3, economic=False, limits=l, now=now)[0])  # D share used up
        self.assertTrue(c.budget_allows(self.queue, 1, economic=True, limits=l, now=now)[0])
        self.assertFalse(c.budget_allows(self.queue, 3, economic=False, limits=lim(44, 27, now), now=now)[0])  # gap

    def test_econ_c_rate_share_and_floor(self):
        now = time.time()
        l = lim(31, 27, now)
        cost_rows = [(now - 100 * 3600 + i, f"T-old{i}", 2, True) for i in range(500)]  # calibrate ~0.062%/launch
        burst = [(now - 600 + i, f"T-b{i}", 2, True) for i in range(40)]
        qs = c.quota_state(self.queue, now, limits=l, rows=cost_rows)
        ok_idle, _, _ = c.allocate(self.queue, 2, True, now=now, rows=cost_rows, qs=qs)
        self.assertTrue(ok_idle)
        # 40 economic-C launches in the last 10 min exceed the econ-C share (2 x fair rate): held until the hour rolls
        ok_burst, why, _ = c.allocate(self.queue, 2, True, now=now, rows=cost_rows + burst, qs=qs)
        self.assertFalse(ok_burst, why)

    def test_moving_economic_ceiling_and_reserve(self):
        now = time.time()
        self.assertTrue(c.budget_allows(self.queue, 1, economic=True, limits=lim(54, 27, now), now=now)[0])  # t1265u: rate fallback, not total hold
        self.assertTrue(c.budget_allows(self.queue, 1, economic=True, limits=lim(80, 160, now), now=now)[0])
        self.assertFalse(c.budget_allows(self.queue, 1, economic=True, limits=lim(89, 160, now), now=now)[0])
        self.assertTrue(c.budget_allows(self.queue, 0, limits=lim(89, 160, now), now=now)[0])
        self.assertFalse(c.budget_allows(self.queue, 0, limits=lim(97, 160, now), now=now)[0])

    def test_rolled_window_is_fresh(self):
        now = time.time()
        l = lim(95, 200, now)  # reading is from the previous window
        ok, why = c.budget_allows(self.queue, 1, economic=True, limits=l, now=now)
        self.assertTrue(ok, why)

    def test_in_flight_launches_count_against_reading(self):
        now = time.time()
        l = lim(52, 27, now)
        l["_seen_mtime"] = now - 1800
        self.assertTrue(c.budget_allows(self.queue, 1, economic=True, limits=l, now=now)[0])
        for i in range(30):  # 30 launches since the reading at ~0.065% each = +2% in flight
            c.record_launch(self.queue, f"T-f{i}", 1, now - 900)
        self.assertFalse(c.budget_allows(self.queue, 1, economic=True, limits=l, now=now)[0])

    def test_week_simulation_never_exhausts_and_never_starves(self):
        """Infinite economic supply, launches whenever allowed (max 20/h): usage stays under the 88% ceiling until the
        reset and no 3-hour stretch has zero allowed economic launches."""
        start = time.time()
        rows, used, cost = [], 0.0, 0.065
        zero_run, worst_zero = 0, 0
        for h in range(167):
            launched = 0
            for m in range(0, 60, 3):
                now = start + h * 3600 + m * 60
                l = {"primary": {"used_percent": used, "window_minutes": WEEK, "resets_at": start + WEEK * 60},
                     "_seen_mtime": now}
                qs = c.quota_state(self.queue, now, limits=l, rows=rows)
                ok, why, _ = c.allocate(self.queue, 1, True, now=now, rows=rows, qs=qs)
                if ok:
                    rows.append((now, f"T-{len(rows)}", 1, True))
                    used += cost
                    launched += 1
            zero_run = 0 if launched else zero_run + 1
            worst_zero = max(worst_zero, zero_run)
            self.assertLess(used, c.ALLOC_CEILING_PCT + 1.0, f"hour {h}: {used:.1f}%")
        self.assertLess(worst_zero, 3, "economic work starved for 3+ hours")
        self.assertGreater(used, 60.0, "allocator left most of the week unused")

    def test_week_simulation_with_maintenance_demand(self):
        """Economic and maintenance demand together: still under the ceiling, economic never starved 3 h."""
        start = time.time()
        rows, used, cost = [], 0.0, 0.065
        zero_run, worst_zero = 0, 0
        for h in range(167):
            econ_launched = 0
            for m in range(0, 60, 3):
                now = start + h * 3600 + m * 60
                l = {"primary": {"used_percent": used, "window_minutes": WEEK, "resets_at": start + WEEK * 60},
                     "_seen_mtime": now}
                qs = c.quota_state(self.queue, now, limits=l, rows=rows)
                for rank, econ in ((1, True), (2, True), (1, False), (2, False), (3, False)):
                    ok, _, _ = c.allocate(self.queue, rank, econ, now=now, rows=rows, qs=qs)
                    if ok:
                        rows.append((now, f"T-{len(rows)}", rank, econ))
                        used += cost
                        econ_launched += 1 if econ else 0
            zero_run = 0 if econ_launched else zero_run + 1
            worst_zero = max(worst_zero, zero_run)
            self.assertLess(used, c.ALLOC_CEILING_PCT + 2.0, f"hour {h}: {used:.1f}%")
        self.assertLess(worst_zero, 3)

    def test_unknown_quota_uses_fallback_count(self):
        now = time.time()
        ok, why = c.budget_allows(self.queue, 1, economic=True, now=now)
        self.assertTrue(ok, why)
        self.assertIn("real quota unknown", why)
        for i in range(40):
            c.record_launch(self.queue, f"T-{i}", 2, now)
        self.assertFalse(c.budget_allows(self.queue, 1, economic=True, now=now)[0])
        self.assertTrue(c.budget_allows(self.queue, 0, now=now)[0])

    def test_fresh_sessions_without_rate_limits_do_not_hide_quota(self):
        """08:58 ET: the newest session files had no rate_limits yet and the window read as unknown."""
        import json, os
        root = self.home / ".codex" / "sessions" / "2026" / "11" / "24"
        root.mkdir(parents=True)
        row = {"payload": {"rate_limits": {"primary": {"used_percent": 31, "window_minutes": WEEK,
                                                       "resets_at": time.time() + 100 * 3600}}}}
        old = root / "rollout-old.jsonl"
        old.write_text(json.dumps(row) + "\n")
        os.utime(old, (time.time() - 600, time.time() - 600))
        for i in range(12):
            (root / f"rollout-new{i}.jsonl").write_text('{"type": "session_meta"}\n')
        self.assertEqual(c.real_rate_limits()["primary"]["used_percent"], 31)

    def test_allocation_status_line(self):
        line = c.allocation_status(self.queue)
        self.assertIn("Codex allocation", line)


if __name__ == "__main__":
    unittest.main()
