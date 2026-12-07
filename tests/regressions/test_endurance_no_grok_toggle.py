"""Endurance window: create state/ENDURANCE_NO_GROK at 10:30 PM ET and remove it
at 5:00 AM ET, as a one-shot that is easy to rerun. The 10 PM nightly batch is
before the window.
"""
from datetime import datetime, timezone, timedelta
from _rt import Base, run
import endurance_no_grok as en

ET = timezone(timedelta(hours=-5))


class EnduranceToggle(Base):
    def setUp(self):
        super().setUp()
        start = datetime(2026, 11, 21, 22, 30, tzinfo=ET)
        end = datetime(2026, 11, 22, 5, 0, tzinfo=ET)
        en.save_window(self.queue, {
            "start": start.isoformat(), "end": end.isoformat(),
            "start_stamp": "2026-11-21 22:30 ET", "end_stamp": "2026-11-22 05:00 ET",
        })

    def test_marker_absent_at_10pm_present_after_1030_gone_at_5am(self):
        ten = datetime(2026, 11, 21, 22, 0, tzinfo=ET)
        r = en.tick(self.queue, when=ten)
        self.assertFalse(r["in_window"])
        self.assertFalse((self.queue / "state" / "ENDURANCE_NO_GROK").exists())
        r = en.tick(self.queue, when=datetime(2026, 11, 21, 22, 30, tzinfo=ET))
        self.assertEqual(r["action"], "start")
        self.assertTrue((self.queue / "state" / "ENDURANCE_NO_GROK").exists())
        r = en.tick(self.queue, when=datetime(2026, 11, 22, 1, 0, tzinfo=ET))
        self.assertEqual(r["action"], "hold")
        self.assertTrue(r["in_window"])
        r = en.tick(self.queue, when=datetime(2026, 11, 22, 5, 0, tzinfo=ET))
        self.assertEqual(r["action"], "stop")
        self.assertFalse((self.queue / "state" / "ENDURANCE_NO_GROK").exists())


if __name__ == "__main__":
    run()
