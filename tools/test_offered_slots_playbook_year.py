#!/usr/bin/env python3
"""Regression: playbook timestamps are not meeting offers, and explicit years are honored.

The Dec 5 2026 Instinct handoff failed because extract_slots read
"Dec 4 2026 8:09 PM ET" as 2027-12-04 20:09 (it ignored the year and
wrapped a past Dec 4 into next year).
"""
import datetime as dt
import unittest

import offered_slots as o

ET = dt.timezone(dt.timedelta(hours=-5))
NOW = dt.datetime(2026, 12, 5, 7, 44, tzinfo=ET)

# Exact string from the send failure / playbook line.
EXACT = "Dec 4 2026 8:09 PM ET"

PRIVACY = (
    "Privacy (Rodney, Nov 25; phone updated Dec 4 2026 8:09 PM ET): never enter "
    "or send a street or home address; if a form requires an address, skip that "
    "role and report SKIP-ADDRESS <company>. If a form requires a phone number, "
    "fill it from the saved Phone line in candidate/application_answers.md."
)


class PlaybookYear(unittest.TestCase):
    def test_exact_string_does_not_become_2027(self):
        slots = o.extract_slots(EXACT, now=NOW)
        self.assertNotIn("2027-12-04 20:09", slots)
        # Explicit year is 2026, so if a slot is extracted at all it is that year.
        for s in slots:
            self.assertTrue(s.startswith("2026-12-04"), s)

    def test_explicit_year_is_used(self):
        slots = o.extract_slots("Can we talk Dec 4 2026 8:09 PM ET?", now=NOW)
        self.assertEqual(slots, ["2026-12-04 20:09"])
        # And not rolled into 2027 just because Dec 4 has already passed this year.
        self.assertNotIn("2027-12-04 20:09", slots)

    def test_privacy_playbook_line_is_not_a_meeting_offer(self):
        slots = o.extract_slots(PRIVACY, now=NOW)
        self.assertNotIn("2027-12-04 20:09", slots)
        self.assertEqual(slots, [])

    def test_real_meeting_offer_still_parses(self):
        slots = o.extract_slots("Wed Dec 9 at 3pm or 4pm ET", now=NOW)
        self.assertEqual(slots, ["2026-12-09 15:00", "2026-12-09 16:00"])

    def test_slash_date_with_year(self):
        slots = o.extract_slots("Are you free 12/9/2026 at 2pm ET?", now=NOW)
        self.assertEqual(slots, ["2026-12-09 14:00"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
