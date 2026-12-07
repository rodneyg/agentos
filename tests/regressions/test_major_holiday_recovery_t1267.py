"""t1266u/t1267u (Nov 25 2026): the day after a major holiday, plus any weekend right after it, is a
no-outreach day. Outreach goes out on the next normal business day (Thanksgiving 2026 -> Mon Nov 30)."""
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo
from _rt import Base
import holidays as h

ET = ZoneInfo("America/Detroit")


class MajorHolidayRecovery(Base):
    def test_thanksgiving_2026_resumes_monday(self):
        for d in (26, 27, 28, 29):
            self.assertFalse(h.contact_gate(datetime(2026, 11, d, 10, tzinfo=ET)).allow, d)
        r = h.contact_gate(datetime(2026, 11, 26, 10, tzinfo=ET))
        self.assertEqual(r.defer_until, datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        self.assertTrue(h.contact_gate(datetime(2026, 11, 30, 9, 0, tzinfo=ET)).allow)

    def test_reusable_every_year_and_major_holiday(self):
        self.assertEqual(h.next_business_day(date(2027, 11, 25)), date(2027, 11, 29))   # Thanksgiving 2027
        # Christmas Fri 2026: the day after is Sat, the weekend runs through Sun, so Monday Dec 28 is open.
        self.assertEqual(h.next_business_day(date(2026, 12, 25)), date(2026, 12, 28))
        self.assertFalse(h.is_business_day(date(2026, 5, 26)))                          # Tue after Memorial Day
        self.assertTrue(h.is_business_day(date(2026, 5, 27)))
        self.assertFalse(h.is_business_day(date(2026, 9, 8)))                           # Tue after Labor Day
        self.assertFalse(h.is_business_day(date(2025, 12, 26)))                         # Fri after Thu Christmas 2025
        self.assertEqual(h.next_business_day(date(2025, 12, 25)), date(2025, 12, 29))

    def test_minor_holiday_does_not_add_a_day(self):
        self.assertTrue(h.is_business_day(date(2026, 11, 12)))   # after Veterans Day
        self.assertTrue(h.is_business_day(date(2026, 10, 13)))   # after Columbus Day

    def test_applications_and_replies_still_open(self):
        fri = datetime(2026, 11, 27, 10, tzinfo=ET)
        self.assertTrue(h.contact_gate(fri, kind="application").allow)
        self.assertTrue(h.contact_gate(fri, is_reply=True).allow)
        self.assertEqual(h.validate_public_text(h.STANDING_INSTRUCTION), [])
        self.assertIn("queues to Monday", h.STANDING_INSTRUCTION)


if __name__ == "__main__":
    unittest.main()
