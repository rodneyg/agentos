"""t1285u (Rodney 9:32 AM): the Mini refreshes state/calendar-busy.json itself at least hourly, alerts when it
goes stale, and never lets a failed read overwrite a good snapshot. Fixture labels are real Google Calendar
week-view aria-label shapes (locations replaced)."""
import datetime as dt
import json
import unittest
from pathlib import Path
from _rt import Base
import calendar_refresh as cr
import headless_guard as hg

LABELS = [
    "1:30pm to 2pm, Person-07 / Example Owner, Example Owner Jr, Accepted, Location: Phone call, November 29, 2026",
    "8am to 9am, Gym, Example Owner Jr, Location: Somewhere, November 29, 2026",
    "11am to 11:15am, Call: Jim Beiermeister (Michigan IT recruiting), Example Owner Jr, Accepted, No location, November 25, 2026",
    "11 to 1pm, EDD phone interview (unemployment), Example Owner Jr, No location, November 23, 2026",
    "3pm to 3:30pm, Something declined, Example Owner Jr, Declined, No location, December 2, 2026",
    "Thanksgiving Day",
    "1:30pm to 2pm, Person-07 / Example Owner, Example Owner Jr, Accepted, Location: Phone call, November 29, 2026",
]
NOW = dt.datetime(2026, 11, 25, 9, 45, tzinfo=cr.ET)


class CalendarSelfRefresh(Base):
    def fetch(self, payload):
        p = Path(self.queue) / "fetch.json"
        p.write_text(json.dumps(payload))
        return str(p)

    def snap(self):
        return json.loads((Path(self.queue) / "state" / "calendar-busy.json").read_text())

    def test_parse_and_write_drops_locations_declined_allday(self):
        r = cr.refresh(Path(self.queue), fetch_json=self.fetch({"ok": True, "labels": LABELS}), alert=False, now=NOW)
        self.assertTrue(r["ok"])
        busy = self.snap()["busy"]
        self.assertEqual(len(busy), 4)  # duplicate, declined and all-day dropped
        k = [b for b in busy if b["summary"].startswith("Person-07")][0]
        self.assertEqual((k["start"][:16], k["end"][11:16]), ("2026-11-29T13:30", "14:00"))
        edd = [b for b in busy if b["summary"].startswith("EDD")][0]
        self.assertEqual(edd["start"][11:16], "11:00")
        self.assertNotIn("Location", json.dumps(busy))
        self.assertNotIn("Example Owner Jr", json.dumps(busy))
        self.assertLess(cr.age_h(Path(self.queue), NOW), 0.01)

    def test_failed_or_empty_read_keeps_good_snapshot_and_alerts_when_stale(self):
        cr.refresh(Path(self.queue), fetch_json=self.fetch({"ok": True, "labels": LABELS}), alert=False, now=NOW)
        good = self.snap()
        alerts = []
        orig = cr._alert
        cr._alert = lambda q, t: alerts.append(t)
        try:
            r = cr.refresh(Path(self.queue), fetch_json=self.fetch({"ok": False, "error": "calendar not signed in"}),
                           now=NOW + dt.timedelta(minutes=30))
            self.assertFalse(r["ok"])
            self.assertEqual(alerts, [])  # 0.5 h old: not stale yet
            r = cr.refresh(Path(self.queue), fetch_json=self.fetch({"ok": True, "labels": ["junk"]}),
                           now=NOW + dt.timedelta(hours=3))
            self.assertFalse(r["ok"])
            self.assertEqual(self.snap(), good)
            self.assertEqual(len(alerts), 1)
            self.assertIn("3.0 h old", alerts[0])
            import needs_rodney_guard as nrg
            self.assertEqual(nrg.gate_alert("CALENDAR-STALE", alerts[0]).action, "ALLOW")
        finally:
            cr._alert = orig

    def test_guard_tick_is_hourly_and_background(self):
        calls = []
        t0 = 1_800_000_000.0
        self.assertTrue(hg.calendar_tick(Path(self.queue), now=t0, popen=lambda *a, **k: calls.append(a)))
        self.assertFalse(hg.calendar_tick(Path(self.queue), now=t0 + 49 * 60, popen=lambda *a, **k: calls.append(a)))
        self.assertTrue(hg.calendar_tick(Path(self.queue), now=t0 + 51 * 60, popen=lambda *a, **k: calls.append(a)))
        self.assertEqual(len(calls), 2)
        self.assertIn("calendar_refresh.py", calls[0][0][2])


if __name__ == "__main__":
    unittest.main()
