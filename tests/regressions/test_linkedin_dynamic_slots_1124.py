"""Nov 24 2026: Instinct LinkedIn prompts must offer live calendar slots, not stale fixed times.

Updated the same day (6:37 PM ET): earliest slot is at least 2 calendar days out
(skip weekends, Thanksgiving Thu Nov 26, and Fri Nov 27), window ends
about 3 offerable business days out, 10 AM-5 PM ET, and times already offered in other
open threads are treated as busy.
"""
import datetime as dt
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


class DynamicSlots(Base):
    def setUp(self):
        super().setUp()
        os.environ["HOME"] = str(self.home)
        sys.modules.pop("meeting_slots", None)
        sys.modules.pop("stage_linkedin_instinct_replies", None)
        import stage_linkedin_instinct_replies as m
        self.m = m
        self.ET = m.holidays.ET
        (self.queue / "state").mkdir(parents=True, exist_ok=True)
        busy = [{"start": "2026-11-25T11:00:00-05:00", "end": "2026-11-25T11:30:00-05:00"},
                {"start": "2026-11-30T10:00:00-05:00", "end": "2026-11-30T16:00:00-05:00"}]
        (self.queue / "state" / "calendar-busy.json").write_text(json.dumps(
            {"fetched_at": "2026-11-24T16:00:00-05:00", "busy": busy}))

    def test_never_past_respects_lead_time_and_buffer(self):
        for now in (dt.datetime(2026, 11, 24, 16, 30, tzinfo=self.ET),
                    dt.datetime(2026, 11, 25, 15, 0, tzinfo=self.ET),
                    dt.datetime(2026, 12, 4, 18, 0, tzinfo=self.ET)):
            slots = self.m.free_slots(self.queue, now)
            self.assertTrue(slots, now)
            earliest = now.date() + dt.timedelta(days=self.m.SLOT_MIN_CALENDAR_DAYS)
            for t in slots:
                self.assertGreater(t, now)
                self.assertGreaterEqual(t.date(), earliest)
                self.assertTrue(self.m.is_offerable_day(t.date()), t)
                self.assertNotIn(t.date(), {dt.date(2026, 11, 26), dt.date(2026, 11, 27)})
                self.assertGreaterEqual((t.hour, t.minute), self.m.SLOT_DAY_START)
                self.assertLessEqual(t + dt.timedelta(minutes=30), t.replace(hour=17, minute=0))
                end = t + dt.timedelta(minutes=30)
                for bs, be in self.m.calendar_busy(self.queue)[0]:
                    self.assertFalse(bs < end + dt.timedelta(minutes=10) and be > t - dt.timedelta(minutes=5), (t, bs))

    def test_tue_evening_skips_wed_thanksgiving_and_friday(self):
        slots = self.m.free_slots(self.queue, dt.datetime(2026, 11, 24, 16, 30, tzinfo=self.ET))
        dates = {t.date() for t in slots}
        self.assertNotIn(dt.date(2026, 11, 25), dates)
        self.assertNotIn(dt.date(2026, 11, 26), dates)
        self.assertNotIn(dt.date(2026, 11, 27), dates)
        self.assertIn(dt.date(2026, 11, 30), dates)
        self.assertTrue(slots)
        self.assertGreaterEqual(slots[0].date(), dt.date(2026, 11, 30))
        # Monday 10:00-16:00 is busy, so no slot in that window.
        self.assertFalse([t for t in slots if t.date() == dt.date(2026, 11, 30) and 10 <= t.hour < 16])

    def test_buffer_blocks_adjacent_slot_on_open_day(self):
        # Mid-morning block on Tuesday Dec 1, an offerable day from Tue evening
        # after Thanksgiving and Fri Nov 27 are skipped.
        busy = [{"start": "2026-12-01T11:00:00-05:00", "end": "2026-12-01T11:30:00-05:00"},
                {"start": "2026-11-30T10:00:00-05:00", "end": "2026-11-30T16:00:00-05:00"}]
        (self.queue / "state" / "calendar-busy.json").write_text(json.dumps(
            {"fetched_at": "2026-11-24T16:00:00-05:00", "busy": busy}))
        slots = self.m.free_slots(self.queue, dt.datetime(2026, 11, 24, 16, 30, tzinfo=self.ET))
        tue = [t for t in slots if t.date() == dt.date(2026, 12, 1)]
        self.assertTrue(tue)
        for t in tue:
            self.assertNotIn((t.hour, t.minute), {(10, 30), (11, 0), (11, 30)})

    def test_prompt_has_no_stale_or_too_soon_slot(self):
        now = dt.datetime(2026, 11, 24, 16, 30, tzinfo=self.ET)
        sentence = self.m.slots_sentence(self.queue, now)
        offered = {s[0].date() for s in self.m.parse_offered_times(sentence, now)}
        self.assertNotIn(dt.date(2026, 11, 24), offered)
        self.assertNotIn(dt.date(2026, 11, 25), offered)
        self.assertNotIn(dt.date(2026, 11, 26), offered)
        self.assertNotIn(dt.date(2026, 11, 27), offered)
        self.assertIn(dt.date(2026, 11, 30), offered)
        src = Path(self.m.__file__).read_text()
        self.assertNotIn("Tue Nov 24 3:30 PM", src)

    def test_stale_or_missing_calendar_says_check_first(self):
        s = self.m.slots_sentence(self.queue, dt.datetime(2026, 11, 28, 9, 0, tzinfo=self.ET))
        self.assertIn("calendar copy is old", s)
        (self.queue / "state" / "calendar-busy.json").unlink()
        self.assertIn("check his Google Calendar", self.m.slots_sentence(self.queue))

    def test_already_offered_slot_in_open_thread_is_skipped(self):
        dest = self.queue / "ready" / "T-9999-linkedin-reply-and-book"
        dest.mkdir(parents=True)
        # Use an open Monday so already-offered times fall inside tonight's window.
        (self.queue / "state" / "calendar-busy.json").write_text(json.dumps(
            {"fetched_at": "2026-11-24T16:00:00-05:00", "busy": []}))
        (dest / "message.txt").write_text(
            "offer these Eastern times: Mon Nov 30 11:00 AM, Mon Nov 30 2:00 PM.\n"
        )
        now = dt.datetime(2026, 11, 24, 18, 37, tzinfo=self.ET)
        slots = self.m.free_slots(self.queue, now)
        offered = {(t.date(), t.hour, t.minute) for t in slots}
        self.assertNotIn((dt.date(2026, 11, 30), 11, 0), offered)
        self.assertNotIn((dt.date(2026, 11, 30), 14, 0), offered)
        self.assertTrue(slots)


if __name__ == "__main__":
    unittest.main(verbosity=1)
