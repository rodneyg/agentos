"""Nov 24 2026 IDLE repeat (14 alerts in 24h after the idle_cause.py lesson): the guard counted only headless + gemini.
Live Claude-lane and cloud-lane jobs and a strained host are work, not idle; a truly empty Mini still alerts."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


class IdleCountsAllLanes(Base):
    def setUp(self):
        super().setUp()
        sys.modules.pop("headless_guard", None)
        import headless_guard
        self.hg = headless_guard
        self.logs = []

    def snap(self, **kw):
        s = {"live": 2, "gemini_live": 0, "live_total": 2, "free": 10, "eligible": 0, "gap": False, "cap": 20,
             "state": "healthy", "threshold": 0}
        s.update(kw)
        return s

    def run3(self, snap):
        st = {}
        for i in range(3):
            st = self.hg.idle_check(self.queue, snap, "none", lambda *a: self.logs.append(a), False, now=1_800_000_000 + i * 400)
        return st

    def test_claude_and_cloud_jobs_count_as_live(self):
        st = self.run3(self.snap(other_live={"claude": 2, "cloud": 4}))
        self.assertFalse(st["alert"])

    def test_strained_host_is_not_idle(self):
        st = self.run3(self.snap(state="strained", other_live={"claude": 0, "cloud": 0}))
        self.assertFalse(st["alert"])

    def test_empty_mini_still_alerts(self):
        os.environ["AQ_TEST_NO_IMSG"] = "1"
        st = self.run3(self.snap(live=0, live_total=0, other_live={"claude": 0, "cloud": 0}))
        self.assertTrue(st["alert"])

    def test_other_lane_live_reads_pid_files(self):
        (self.queue / "claude").mkdir(exist_ok=True)
        (self.queue / "claude" / "T-1.pid").write_text(str(os.getpid()))
        (self.queue / "claude" / "T-2.pid").write_text("999999")
        self.assertEqual(self.hg.other_lane_live(self.queue)["claude"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
