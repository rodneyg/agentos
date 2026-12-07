#!/usr/bin/env python3
"""Real travel time instead of a guessed buffer (Dec 4 2026 drive-time miss: guessed 20 to 25 min, actual about 30).
Fakes only: no Maps calls. Exit 0 only if everything passes."""
import datetime as dt, os, sys, tempfile, unittest
from pathlib import Path
os.environ["AQ_CALENDAR_NO_AUTO_REFRESH"] = "1"
T = Path(__file__).resolve().parent
sys.path.insert(0, str(T))
import scheduling as S
import travel_time as TT
ET = S.ET


def d(h, m=0):
    return dt.datetime(2026, 12, 8, h, m, tzinfo=ET)


EVS = [S.Event(d(9), d(10), "[In person] Gym", "Example Gym", in_person=True),
       S.Event(d(14), d(15), "[In person] Meetup", "Bamboo Example City", in_person=True)]


class Travel(unittest.TestCase):
    def test_gap_shorter_than_real_drive_is_refused(self):
        tc = S.travel_conflicts(d(10, 15), d(11), "Birmingham, MI", EVS, travel_fn=lambda o, de, dep: 30)
        self.assertEqual(len(tc), 1)
        self.assertEqual((tc[0]["direction"], tc[0]["gap_min"], tc[0]["needed_min"], tc[0]["verified"]), ("before", 15, 30, True))

    def test_gap_that_covers_the_drive_passes(self):
        self.assertEqual(S.travel_conflicts(d(10, 45), d(11), "Birmingham, MI", EVS, travel_fn=lambda *a: 30), [])

    def test_failed_lookup_uses_conservative_unverified_fallback(self):
        tc = S.travel_conflicts(d(10, 30), d(11), "Birmingham, MI", EVS, travel_fn=lambda *a: None)
        self.assertEqual(tc[0]["needed_min"], S.TRAVEL_FALLBACK_MIN)
        self.assertFalse(tc[0]["verified"])

    def test_next_stop_is_checked_too(self):
        tc = S.travel_conflicts(d(13), d(13, 40), "Olivetown, MI", EVS, travel_fn=lambda *a: 35)
        self.assertEqual([t["direction"] for t in tc], ["after"])

    def test_no_location_means_no_travel_check_and_flat_buffer_rules_unchanged(self):
        self.assertEqual(S.travel_conflicts(d(10, 1), d(11), "", EVS, travel_fn=lambda *a: 99), [])

    def test_assert_no_conflict_raises_travel_conflict(self):
        with tempfile.TemporaryDirectory() as q:
            with self.assertRaises(S.TravelConflict):
                S.assert_no_conflict(d(10, 15), d(11), q, recheck=False, events=EVS, location="Birmingham, MI", travel_fn=lambda *a: 30)
            ok = S.assert_no_conflict(d(10, 45), d(11), q, recheck=False, events=EVS, location="Birmingham, MI", travel_fn=lambda *a: 30)
            self.assertTrue(ok["travel_checked"])


class Lookup(unittest.TestCase):
    def test_plan_minutes_adds_margin_and_rounds_up(self):
        self.assertEqual(TT.plan_minutes_from_raw(25), 30)    # 25 + max(5, 4) = 30
        self.assertEqual(TT.plan_minutes_from_raw(21), 30)    # 21 + 5 = 26 -> 30 (the Dec 4 case: 21 raw, ~30 real)
        self.assertEqual(TT.plan_minutes_from_raw(60), 70)    # 60 + 9 = 69 -> 70

    def test_failure_is_loud_never_a_guess(self):
        with tempfile.TemporaryDirectory() as q:
            r = TT.lookup("Birmingham, MI", "Example City, MI", queue=q, runner=lambda *a: {"ok": False, "error": "route-failed"})
            self.assertFalse(r["ok"])
            self.assertIsNone(r["plan_minutes"])
            self.assertIn("google.com/maps", r["maps_url"])

    def test_home_origin_is_flagged_as_an_assumption_and_results_cached(self):
        calls = []
        def fake(o, de, dep):
            calls.append(1)
            return {"ok": True, "minutes": 14, "miles": 7.0, "source": "fake"}
        with tempfile.TemporaryDirectory() as q:
            r1 = TT.lookup("", "Olivetown, MI", queue=q, runner=fake)
            r2 = TT.lookup("", "Olivetown, MI", queue=q, runner=fake)
            self.assertEqual(r1["plan_minutes"], 20)
            self.assertTrue(r1["assumptions"] and r2["assumptions"])
            self.assertEqual(len(calls), 1)
            self.assertTrue(r2["cached"])


if __name__ == "__main__":
    unittest.main()
