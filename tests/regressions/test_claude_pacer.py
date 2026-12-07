#!/usr/bin/env python3
"""Scheduled Claude pacer: weekly curve, session 90% stop, window checks.
Never calls the real Claude CLI or launchd.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

from _rt import Base, run
import claude_pacer as cp
import claude_quota as cq

ET = ZoneInfo("America/Detroit")


class ClaudePacerCurve(Base):
    def test_targets_this_week(self):
        reset = dt.datetime(2026, 11, 28, 6, 0, tzinfo=ET)
        end_tue = dt.datetime(2026, 11, 24, 23, 59, tzinfo=ET)
        end_wed = dt.datetime(2026, 11, 25, 23, 59, tzinfo=ET)
        thu_noon = dt.datetime(2026, 11, 26, 12, 0, tzinfo=ET)
        thu_night = dt.datetime(2026, 11, 26, 23, 59, tzinfo=ET)
        self.assertAlmostEqual(cp.target_weekly_pct(end_tue, reset)[0], 20.0, places=1)
        self.assertAlmostEqual(cp.target_weekly_pct(end_wed, reset)[0], 55.0, places=1)
        self.assertAlmostEqual(cp.target_weekly_pct(thu_noon, reset)[0], 75.0, places=1)
        self.assertAlmostEqual(cp.target_weekly_pct(thu_night, reset)[0], 90.0, places=1)
        # Midpoint between week start (Fri 21 6:00, 0%) and end of Tuesday (20%).
        # Not required to be exact 10%; just strictly between 0 and 20.
        tue_noon = dt.datetime(2026, 11, 24, 12, 0, tzinfo=ET)
        pct, _ = cp.target_weekly_pct(tue_noon, reset)
        self.assertGreater(pct, 0.0)
        self.assertLess(pct, 20.0)

    def test_curve_is_informational_and_limits_control_window(self):
        reset = dt.datetime(2026, 11, 28, 6, 0, tzinfo=ET)
        now = dt.datetime(2026, 11, 24, 14, 0, tzinfo=ET)  # afternoon window
        pos, target, _ = cp.curve_position(40.0, now, reset)
        self.assertEqual(pos, "ahead")
        inside, why = cp.in_run_window(now, reset, weekly=40.0, session=10.0)
        self.assertTrue(inside)
        self.assertIn("ahead", why)
        pos, target, _ = cp.curve_position(2.0, now, reset)
        self.assertEqual(pos, "behind")
        inside, why = cp.in_run_window(now, reset, weekly=2.0, session=22.0)
        self.assertTrue(inside, why)
        status = cp.position_and_window(2.0, 22.0, now, reset)
        self.assertTrue(status["speed_up"])
        self.assertFalse(status["throttle"])

    def test_budget_not_clock_and_session_stop(self):
        reset = dt.datetime(2026, 11, 28, 6, 0, tzinfo=ET)
        # 12:00 used to be a mid-day clock gap. Budget, not the clock, decides.
        noon = dt.datetime(2026, 11, 24, 12, 0, tzinfo=ET)
        inside, why = cp.in_run_window(noon, reset, weekly=2.0, session=10.0)
        self.assertTrue(inside, why)
        late = dt.datetime(2026, 11, 24, 23, 0, tzinfo=ET)
        inside, why = cp.in_run_window(late, reset, weekly=2.0, session=10.0)
        self.assertTrue(inside, why)
        # On track after 20:00 also stays open (no 8 PM stop).
        inside, why = cp.in_run_window(late, reset, weekly=19.0, session=10.0)
        self.assertTrue(inside, why)
        # Session stop line and ahead-of-curve still close.
        now = dt.datetime(2026, 11, 24, 14, 0, tzinfo=ET)
        inside, why = cp.in_run_window(now, reset, weekly=2.0, session=90.0)
        self.assertFalse(inside)
        self.assertIn("90", why)

    def test_tick_does_not_start_when_asked_not_to(self):
        now = dt.datetime(2026, 11, 24, 14, 0, tzinfo=ET)
        reset = dt.datetime(2026, 11, 28, 6, 0, tzinfo=ET)
        cq.write_limits(self.queue, {
            "weekly_used_percent": 2.0,
            "session_used_percent": 22.0,
            "resets_at": reset.isoformat(),
        })
        status = cp.tick(
            self.queue,
            now=now,
            usage={"week_pct": 2.0, "session_pct": 22.0},
            poll=False,
            start=False,
        )
        self.assertTrue(status["in_window"])
        self.assertFalse(status.get("started_pid"))
        self.assertTrue((self.queue / cp.STATE_REL).is_file())

    def test_cli_accepts_queue_after_subcommand(self):
        # launchd may pass: claude_pacer.py tick --queue DIR --no-poll --no-start
        rc = cp.main(["tick", "--queue", str(self.queue), "--no-poll", "--no-start"])
        self.assertEqual(rc, 0)
        rc = cp.main(["--queue", str(self.queue), "status"])
        self.assertEqual(rc, 0)

    def test_parse_usage_text(self):
        text = (
            "Current session: 22% used · resets Nov 24 at 5:20pm (America/Detroit)\n"
            "Current week (all models): 2% used · resets Nov 28 at 6am (America/Detroit)\n"
        )
        parsed = cp.parse_usage_text(text)
        self.assertEqual(parsed["session_pct"], 22.0)
        self.assertEqual(parsed["week_pct"], 2.0)
        now = dt.datetime(2026, 11, 24, 13, 42, tzinfo=ET)
        reset = cp._parse_reset_phrase(parsed["week_reset"], now)
        self.assertEqual(reset, dt.datetime(2026, 11, 28, 6, 0, tzinfo=ET))


if __name__ == "__main__":
    run()
