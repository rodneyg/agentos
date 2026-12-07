#!/usr/bin/env python3
"""Scheduled-email scatter times (Rodney t1428u-t1432u, Nov 26 2026).

Scheduled emails go out 6:00-7:30 AM ET at a random-looking minute, never on
the hour or a quarter hour, each on its own minute. 6:52 AM is reserved for
the Person-03 email. This test never sends mail.
"""
from __future__ import annotations

import importlib
import os
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue")) / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

ET = ZoneInfo("America/Detroit")
MON = date(2026, 11, 30)


def _reload():
    import holidays
    import send_scatter
    importlib.reload(send_scatter)
    importlib.reload(holidays)
    return send_scatter, holidays


class ScatterWindow(unittest.TestCase):
    def test_preferred_window_is_6_to_730_et(self):
        ss, _ = _reload()
        start, end = ss.preferred_bounds()
        self.assertEqual((start.hour, start.minute, end.hour, end.minute), (6, 0, 7, 30))

    def test_first_slot_is_601_not_600_or_652(self):
        ss, _ = _reload()
        first = ss.first_scheduled_open(MON)
        self.assertEqual(first, datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        self.assertFalse(ss.is_forbidden_minute(first))
        self.assertTrue(ss.is_forbidden_minute(datetime(2026, 11, 30, 6, 0, tzinfo=ET)))
        self.assertTrue(ss.is_forbidden_minute(datetime(2026, 11, 30, 6, 52, tzinfo=ET)))
        for mm in (0, 15, 30, 45):
            self.assertTrue(ss.is_forbidden_minute(datetime(2026, 11, 30, 7, mm, tzinfo=ET)))

    def test_assign_unique_off_quarter_minutes_avoids_person03(self):
        ss, _ = _reload()
        times = ss.assign_times(30, MON, seed="t1432u-monday", meetings=[])
        self.assertEqual(len(times), 30)
        self.assertEqual(len(set(times)), 30)
        self.assertEqual(len({(t.hour, t.minute) for t in times}), 30)
        in_window = 0
        for t in times:
            self.assertEqual(t.tzinfo, ET)
            self.assertEqual(t.date(), MON)
            self.assertNotIn(t.minute, {0, 15, 30, 45}, t)
            self.assertNotEqual((t.hour, t.minute), (6, 52), t)
            self.assertGreaterEqual((t.hour, t.minute), (6, 0))
            self.assertLess(t.hour, 9)
            if (t.hour, t.minute) <= (7, 30):
                in_window += 1
        self.assertEqual(in_window, 30)
        cap = ss.window_hourly_cap()
        for t in times:
            n = sum(1 for o in times if 0 < (t - o).total_seconds() <= 3600)
            self.assertLess(n, cap, t)
        self.assertEqual(ss.assign_times(30, MON, seed="t1432u-monday", meetings=[]), times)

    def test_48_fit_in_window_under_window_cap(self):
        ss, _ = _reload()
        self.assertEqual(ss.window_hourly_cap(), 33)
        self.assertEqual(ss.outside_hourly_cap(), 20)
        times = ss.assign_times(48, MON, seed="t1432u-48", meetings=[])
        self.assertEqual(len(times), 48)
        cap = ss.window_hourly_cap()
        for t in times:
            self.assertEqual(t.date(), MON)
            self.assertNotIn(t.minute, {0, 15, 30, 45}, t)
            self.assertNotEqual((t.hour, t.minute), (6, 52), t)
            self.assertGreaterEqual((t.hour, t.minute), (6, 0))
            self.assertLessEqual((t.hour, t.minute), (7, 30))
            n = sum(1 for o in times if 0 < (t - o).total_seconds() <= 3600)
            self.assertLess(n, cap, t)

    def test_spill_past_730_uses_outside_cap(self):
        ss, _ = _reload()
        # A batch larger than the window can hold under cap 33 still spills, and
        # times after 7:30 stay under the outside cap of 20.
        times = ss.assign_times(70, MON, seed="t1432u-spill", meetings=[])
        self.assertEqual(len(times), 70)
        late = [t for t in times if (t.hour, t.minute) > (7, 30)]
        self.assertTrue(late, "70 sends should spill past 7:30 even with the window cap of 33")
        win_cap = ss.window_hourly_cap()
        out_cap = ss.outside_hourly_cap()
        for t in times:
            self.assertNotIn(t.minute, {0, 15, 30, 45}, t)
            self.assertNotEqual((t.hour, t.minute), (6, 52), t)
            self.assertLess(t.hour, 17)
            n = sum(1 for o in times if 0 < (t - o).total_seconds() <= 3600)
            limit = win_cap if (t.hour, t.minute) <= (7, 30) else out_cap
            self.assertLess(n, limit, t)

    def test_outside_cap_stays_20_after_window(self):
        ss, _ = _reload()
        late = datetime(2026, 11, 30, 9, 50, tzinfo=ET)
        self.assertEqual(ss.hourly_cap(late), 20)
        early = datetime(2026, 11, 30, 6, 20, tzinfo=ET)
        self.assertEqual(ss.hourly_cap(early), 33)

    def test_skips_meeting_pause(self):
        ss, _ = _reload()
        pause = (
            datetime(2026, 11, 30, 6, 20, tzinfo=ET),
            datetime(2026, 11, 30, 6, 40, tzinfo=ET),
        )
        times = ss.assign_times(8, MON, seed="t1432u-pause", meetings=[pause])
        for t in times:
            self.assertFalse(ss.in_meeting_pause(t, [pause]), t)

    def test_next_open_slot_after_blackout_is_601(self):
        ss, h = _reload()
        wed_late = datetime(2026, 11, 25, 17, 5, tzinfo=ET)
        self.assertEqual(h.next_outreach_open(wed_late), datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        self.assertEqual(h.next_send_time(wed_late), datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        self.assertEqual(ss.next_open_slot(datetime(2026, 11, 30, 5, 0, tzinfo=ET), meetings=[]),
                         datetime(2026, 11, 30, 6, 1, tzinfo=ET))

    def test_gate_blocks_before_6_allows_601_and_does_not_use_652(self):
        ss, h = _reload()
        early = h.outreach_gate("2026-11-30T05:59:00-05:00", kind="outreach")
        self.assertFalse(early.allow)
        self.assertEqual(early.defer_until, datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        self.assertTrue(h.outreach_gate("2026-11-30T06:01:00-05:00", kind="outreach").allow)
        self.assertTrue(h.outreach_gate("2026-11-30T07:29:00-05:00", kind="outreach").allow)
        # 6:52 is reserved for assignment, but it is inside send hours.
        self.assertTrue(h.outreach_gate("2026-11-30T06:52:00-05:00", kind="outreach").allow)
        self.assertTrue(ss.is_forbidden_minute(datetime(2026, 11, 30, 6, 52, tzinfo=ET)))

    def test_legacy_start_hour_9_still_opens_at_601(self):
        _, h = _reload()
        when = datetime(2026, 11, 26, 12, 0, tzinfo=ET)
        self.assertEqual(h.next_send_time(when, start_h=9, end_h=17),
                         datetime(2026, 11, 30, 6, 1, tzinfo=ET))


if __name__ == "__main__":
    unittest.main()
