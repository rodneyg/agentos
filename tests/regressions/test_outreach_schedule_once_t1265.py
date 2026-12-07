"""t1265u: 198 ada-outreach-send launches overnight each deferred and were filed RUN_FAILED. A closed-window or
holiday send ticket must be scheduled ONCE for the earliest permitted time and not launched; a runner-level DEFERRED
result is a deferral, not a failure."""
import datetime as dt
import importlib.util
import os
import sys
import unittest
from zoneinfo import ZoneInfo
from _rt import AQ, Base
import holidays as h
import attempts

ET = ZoneInfo("America/Detroit")


class OutreachScheduleOnce(Base):
    def test_next_send_time_calendar(self):
        f = lambda *a: h.next_send_time(dt.datetime(*a, tzinfo=ET))
        self.assertEqual(f(2026, 11, 25, 2, 0), dt.datetime(2026, 11, 25, 6, 1, tzinfo=ET))      # pre-window
        self.assertEqual(f(2026, 11, 25, 10, 0), dt.datetime(2026, 11, 25, 10, 0, tzinfo=ET))    # open now
        self.assertEqual(f(2026, 11, 25, 21, 0), dt.datetime(2026, 11, 30, 6, 1, tzinfo=ET))     # Wed night -> Mon
        self.assertEqual(f(2026, 11, 26, 12, 0), dt.datetime(2026, 11, 30, 6, 1, tzinfo=ET))     # Thanksgiving
        self.assertEqual(f(2026, 11, 28, 12, 0), dt.datetime(2026, 11, 30, 6, 1, tzinfo=ET))     # recovery weekend

    def test_deferred_status_is_not_run_failed(self):
        self.assertEqual(attempts.run_stage("DEFERRED"), "DEFERRED")
        self.assertEqual(attempts.stage_for("DEFERRED", "FAIL"), "DEFERRED")
        self.assertEqual(attempts.run_stage("FAILED"), "RUN_FAILED")

    def test_dispatcher_schedules_once_and_never_launches(self):
        src = AQ / "dispatch_pass.py"
        text = src.read_text()
        self.assertIn("schedule_closed_outreach(entry)", text)
        old = sys.argv
        sys.argv = ["dispatch_pass.py", str(self.queue)]
        try:
            spec = importlib.util.spec_from_file_location("dp_t1265", src)
            dp = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(dp)
        finally:
            sys.argv = old
        t = self.queue / "ready" / "T-9901-ada-outreach-send-1125-0200"
        t.mkdir(parents=True)
        night = dt.datetime(2026, 11, 25, 23, 30, tzinfo=ET)
        writes = []
        for _ in range(50):  # 50 dispatcher passes while closed
            r = dp.schedule_closed_outreach(t, now=night)
            writes.append(r)
        self.assertEqual(set(writes), {"2026-11-30 06:01"})
        self.assertEqual((t / "NOT_BEFORE").read_text().strip(), "2026-11-30 06:01")
        self.assertEqual(
            dp.scheduled_for(t, now=dt.datetime(2026, 11, 25, 23, 31)),
            "2026-11-30 06:01",
        )
        open_time = dt.datetime(2026, 11, 30, 9, 5, tzinfo=ET)
        self.assertIsNone(dp.schedule_closed_outreach(t, now=open_time))


if __name__ == "__main__":
    unittest.main()
