"""Steering (COS-23, Nov 20 9:31 PM ET): the launchd split hang-kills a pass after 600 s and logs
`hung-killed`. The morning proof must count those so a night of silent restarts is visible.
"""
import datetime as dt
from _rt import Base, write_events, run
import capacity_guardian as cg


class HungKilledCounted(Base):
    def test_hung_killed_events_are_counted_and_printed(self):
        start = dt.datetime(2026, 11, 19, 22, 0)
        end = dt.datetime(2026, 11, 20, 4, 0)
        write_events(self.queue, [
            (start + dt.timedelta(hours=1), "dispatcher", "hung-killed", "run exceeded 600s; killed pid 1"),
            (start + dt.timedelta(hours=2), "guardian", "hung-killed", "run exceeded 600s; killed pid 2"),
            (start + dt.timedelta(hours=3), "watchdog", "launchd-pass", "mode=full"),
        ])
        rep = cg.build_morning_proof(self.queue, now=end, window_start=start, window_end=end, docs_fn=lambda *a, **k: {})
        self.assertEqual(rep["hung_killed_count"], 2)
        self.assertEqual({h["service"] for h in rep["hung_killed"]}, {"dispatcher", "guardian"})
        text = cg.format_morning_proof(rep)
        self.assertIn("Hung-killed", text)


if __name__ == "__main__":
    run()
