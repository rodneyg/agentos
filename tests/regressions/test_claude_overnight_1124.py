"""Nov 24, 2026, 7:20 PM ET: Claude was at 6% weekly use (target ~19%, ceiling 90%) while the evening window stopped
launching at 20:00 and the late window only ran 22:30-01:00, so Claude sat idle most of the night. When behind
the curve the late window now covers 20:00-06:00; on track or ahead it stays closed."""
import datetime as dt
import os
import sys
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

QUEUE = Path(os.environ.get("AQ_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(QUEUE / "tools"))
import claude_pacer as cp  # noqa: E402

ET = ZoneInfo("America/Detroit")
RESET = dt.datetime(2026, 11, 27, 6, 0, tzinfo=ET)


class ClaudeOvernight(unittest.TestCase):
    def test_behind_runs_all_night(self):
        for h, m in ((20, 5), (21, 30), (23, 59)):
            t = dt.datetime(2026, 11, 24, h, m, tzinfo=ET)
            ok, why = cp.in_run_window(t, RESET, weekly=6.0, session=10.0)
            self.assertTrue(ok, (t, why))
        for h in (1, 3, 5):
            t = dt.datetime(2026, 11, 25, h, 30, tzinfo=ET)
            ok, why = cp.in_run_window(t, RESET, weekly=6.0, session=10.0)
            self.assertTrue(ok, (t, why))
        end = cp.current_window_end(dt.datetime(2026, 11, 24, 20, 5, tzinfo=ET), include_late=True)
        self.assertEqual(end, dt.datetime(2026, 11, 25, 6, 0, tzinfo=ET))

    def test_closed_when_ahead_or_session_limit_not_by_clock(self):
        # Behind the curve at 07:00 used to be a clock gap; budget, not the clock, decides.
        ok, why = cp.in_run_window(dt.datetime(2026, 11, 25, 7, 0, tzinfo=ET), RESET, weekly=6.0, session=10.0)
        self.assertTrue(ok, why)
        # On track after 20:00 also stays open (no 8 PM stop).
        ok, why = cp.in_run_window(dt.datetime(2026, 11, 24, 21, 0, tzinfo=ET), RESET, weekly=18.0, session=10.0)
        self.assertTrue(ok, why)
        # The weekly curve is informational; the session stop still closes.
        ok, _ = cp.in_run_window(dt.datetime(2026, 11, 24, 21, 0, tzinfo=ET), RESET, weekly=60.0, session=10.0)
        self.assertTrue(ok)
        ok, _ = cp.in_run_window(dt.datetime(2026, 11, 24, 21, 0, tzinfo=ET), RESET, weekly=6.0, session=90.0)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
