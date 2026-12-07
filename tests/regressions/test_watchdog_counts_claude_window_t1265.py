"""t1265u: IDLE-ALERT reported 'claude 0' while the Claude window runner had 3 live workers (Nov 25 06:19-09:00)."""
import os
import unittest
from _rt import Base
import headless_guard as hg


class WindowCount(Base):
    def test_window_workers_count_as_live(self):
        pids = self.queue / "projects" / "claude-onboarding" / "window-20261125-0850" / "pids"
        pids.mkdir(parents=True)
        (pids / "T-1-a.pid").write_text(f"{os.getpid()}\n")
        (pids / "T-2-b.pid").write_text("999999\n")  # dead
        (pids / "T-3-c.pid").write_text(f"{os.getpid()}\n")  # same pid counted once
        out = hg.other_lane_live(self.queue)
        self.assertEqual(out["claude_window"], 1)
        self.assertEqual(out["claude"], 1)

    def test_no_window_dir(self):
        self.assertEqual(hg.other_lane_live(self.queue).get("claude"), 0)


if __name__ == "__main__":
    unittest.main()
