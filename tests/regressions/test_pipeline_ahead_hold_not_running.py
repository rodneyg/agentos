"""Incident: Nov 20-21 overnight. T-9163-pipeline-ahead-revenue sat on HOLD in ready/
(no RESULT.md) and _discovery_running treated it as an open hunt, so every later
revenue hunt was skipped while coverage fell to 0.0 h.
Fix: HOLD and RESULT folders do not count as a running hunt. The 3h coverage
floor also applies outside the overnight window.
"""
from datetime import datetime, timedelta, timezone
from _rt import Base, make_task, run
import pipeline_ahead as pa

ET = timezone(timedelta(hours=-5))


class HoldHunt(Base):
    def test_hold_hunt_is_not_running(self):
        make_task(self.queue / "ready", "T-9163", "pipeline-ahead-revenue", hold=True)
        self.assertFalse(pa._discovery_running(self.queue, "revenue", self.home))
        make_task(self.home, "T-100", "pipeline-ahead-jobs")
        self.assertTrue(pa._discovery_running(self.queue, "jobs", self.home))
        make_task(self.home, "T-101", "pipeline-ahead-product", result="STATUS: SUCCESS\n")
        self.assertFalse(pa._discovery_running(self.queue, "product", self.home))

    def test_cover_gap_uses_3h_floor_in_daytime(self):
        # Afternoon, no staged work: gap should be against the 3h floor, not 0.
        when = datetime(2026, 11, 21, 14, 0, tzinfo=ET)
        cover = pa.overnight_cover_gap(self.queue, when=when, home=self.home)
        self.assertGreaterEqual(cover["target_h"], 3.0)
        self.assertGreater(cover["gap_min"], 0)


if __name__ == "__main__":
    run()
