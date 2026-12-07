"""Rodney, Nov 24, 2026, 6:37 PM ET: meeting offers default to 2 days out.

Run as of Tuesday evening Nov 24: no same-day or next-day slots, no Thanksgiving
Thu Nov 26, no Fri Nov 27, first slot at least 2 calendar days out, window
about Mon Nov 30 to Tue Dec 1, 10 AM-5 PM ET.
"""
import datetime as dt
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


class MeetingLeadTime(Base):
    def setUp(self):
        super().setUp()
        os.environ["HOME"] = str(self.home)
        sys.modules.pop("meeting_slots", None)
        import meeting_slots as m
        self.m = m
        self.ET = m.holidays.ET
        (self.queue / "state").mkdir(parents=True, exist_ok=True)
        (self.queue / "state" / "calendar-busy.json").write_text(json.dumps({
            "fetched_at": "2026-11-24T18:00:00-05:00",
            "busy": [
                {"start": "2026-11-25T10:15:00-05:00", "end": "2026-11-25T10:55:00-05:00"},
                {"start": "2026-11-26T10:15:00-05:00", "end": "2026-11-26T10:55:00-05:00"},
                {"start": "2026-11-27T10:15:00-05:00", "end": "2026-11-27T10:55:00-05:00"},
                {"start": "2026-11-30T10:15:00-05:00", "end": "2026-11-30T10:55:00-05:00"},
                {"start": "2026-12-01T10:15:00-05:00", "end": "2026-12-01T10:55:00-05:00"},
            ],
        }))

    def test_tue_evening_no_wed_or_thanksgiving_first_slot_two_days_out(self):
        now = dt.datetime(2026, 11, 24, 18, 37, tzinfo=self.ET)
        start, stop = self.m.offer_window(now)
        self.assertEqual(start, dt.date(2026, 11, 30))
        self.assertEqual(stop, dt.date(2026, 12, 1))
        slots = self.m.free_slots(self.queue, now)
        self.assertTrue(slots)
        self.assertGreaterEqual(slots[0].date(), dt.date(2026, 11, 30))
        dates = {t.date() for t in slots}
        self.assertNotIn(dt.date(2026, 11, 24), dates)
        self.assertNotIn(dt.date(2026, 11, 25), dates)  # next day
        self.assertNotIn(dt.date(2026, 11, 26), dates)  # Thanksgiving
        self.assertNotIn(dt.date(2026, 11, 27), dates)  # day after Thanksgiving
        self.assertNotIn(dt.date(2026, 11, 28), dates)  # Saturday
        self.assertNotIn(dt.date(2026, 11, 29), dates)  # Sunday
        self.assertIn(dt.date(2026, 11, 30), dates)
        self.assertIn(dt.date(2026, 12, 1), dates)
        self.assertTrue(all(t.date() <= dt.date(2026, 12, 1) for t in slots))
        for t in slots:
            self.assertGreaterEqual((t.hour, t.minute), (10, 0))
            self.assertLessEqual(t + dt.timedelta(minutes=30), t.replace(hour=17, minute=0))
        # 10:15-10:55 busy plus buffers knocks out 10:00 and 10:30; 11:00 is open.
        mon = [t for t in slots if t.date() == dt.date(2026, 11, 30)]
        self.assertTrue(mon)
        for t in mon:
            self.assertNotIn((t.hour, t.minute), {(10, 0), (10, 30)})

    def test_prefer_three_days_over_one(self):
        now = dt.datetime(2026, 11, 24, 18, 37, tzinfo=self.ET)
        slots = self.m.free_slots(self.queue, now)
        # Wednesday is 1 day out; Monday is 3 business days. Never pick Wednesday.
        self.assertFalse([t for t in slots if t.date() == dt.date(2026, 11, 25)])
        self.assertTrue([t for t in slots if t.date() == dt.date(2026, 11, 30)])

    def test_reserved_slots_are_not_reused(self):
        now = dt.datetime(2026, 11, 24, 18, 37, tzinfo=self.ET)
        first = self.m.free_slots(self.queue, now, count=2)
        self.assertTrue(first)
        second = self.m.free_slots(self.queue, now, count=2, reserved=first)
        self.assertTrue(second)
        self.assertEqual(set(first).intersection(second), set())


if __name__ == "__main__":
    unittest.main(verbosity=1)
