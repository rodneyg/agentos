"""Incident: Nov 22 2026 verdict window 12:30-15:00 ET (COS-30). econ-refresh ran on a 3 h
StartInterval; a manual kickstart at 12:02 moved the next run to 15:02, so (e) Source refresh
FAILED with no Jobs or Gmail refresh inside the 2.5 h window. Fix: 90 min interval, so every
2.5 h window (and every 8 h freshness bound) contains at least one scheduled run.
"""
import plistlib
from pathlib import Path
from _rt import Base, run

PLIST = Path.home() / "Library/LaunchAgents/com.exampleowner.agentqueue.econ-refresh.plist"


class EconRefreshInterval(Base):
    def test_interval_fits_shortest_verdict_window(self):
        if not PLIST.exists():
            self.skipTest("econ-refresh plist not installed")
        data = plistlib.loads(PLIST.read_bytes())
        interval = int(data.get("StartInterval", 0))
        self.assertGreater(interval, 0)
        self.assertLessEqual(interval, 5400, "econ-refresh must run at least every 90 min (2.5 h windows, 8 h freshness)")


if __name__ == "__main__":
    run()
