"""Incident class: T-16819 was launched on Codex/headless at 10:04:22 ET Nov 25,
then claude_window_supervisor.prepare rewrote LANE=claude on the already-running
$HOME dest and started claude.sh in the same folder.
Guard: dest that already exists is never prepared or lane-rewritten, and
lane_lock refuses a second live lane for the same ticket.
"""
import os
from pathlib import Path
from _rt import Base, run
import lane_lock
import claude_window_supervisor as cws


class LaneLockSingleLane(Base):
    def test_acquire_blocks_second_lane(self):
        self.assertTrue(lane_lock.acquire(self.queue, "T-16819-econ-advance", "headless", self.queue / "dest"))
        self.assertFalse(lane_lock.acquire(self.queue, "T-16819-econ-advance", "claude", self.queue / "dest"))
        # same lane + same pid is idempotent
        self.assertTrue(lane_lock.acquire(self.queue, "T-16819-econ-advance", "headless", self.queue / "dest"))
        lane_lock.release(self.queue, "T-16819", "headless")
        self.assertTrue(lane_lock.acquire(self.queue, "T-16819", "claude", self.queue / "dest"))

    def test_stale_lock_is_replaced(self):
        path = lane_lock.lock_path(self.queue, "T-99999")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"lane":"headless","pid":99999999,"folder":"","at":0}\n')
        self.assertTrue(lane_lock.acquire(self.queue, "T-99999", "claude"))

    def test_prepare_does_not_rewrite_existing_dest(self):
        home = Path(self.root) / "home_jobs"
        home.mkdir()
        dest = home / "T-16819-econ-advance-verified-leads"
        dest.mkdir()
        (dest / "LANE").write_text("headless\n")
        (dest / "TASK.md").write_text("running\n")
        # src is gone (already claimed)
        prev_home = cws.HOME
        try:
            cws.HOME = home
            self.assertIsNone(cws.prepare(self.queue / "ready" / dest.name))
            self.assertEqual((dest / "LANE").read_text().strip(), "headless")
        finally:
            cws.HOME = prev_home

    def test_discover_skips_existing_dest(self):
        home = Path(self.root) / "home_jobs2"
        home.mkdir()
        name = "T-16819-econ-advance-verified-leads"
        dest = home / name
        dest.mkdir()
        (dest / "LANE").write_text("headless\n")
        src = self.queue / "ready" / name
        src.mkdir()
        (src / "TASK.md").write_text("Board row: T-16819\nPurpose: test\n")
        (src / "LANE").write_text("headless\n")
        # eligible() may filter; we only assert dest.exists() is skipped
        prev_home = cws.HOME
        try:
            cws.HOME = home
            found = cws.discover(self.queue, set())
            self.assertFalse(any(p.name == name for p in found))
        finally:
            cws.HOME = prev_home

    def test_dispatch_and_supervisor_call_the_lock(self):
        from _rt import AQ
        dp = (AQ / "dispatch_pass.py").read_text()
        sv = (AQ / "tools" / "claude_window_supervisor.py").read_text()
        self.assertIn("lane_lock.acquire", dp)
        self.assertIn("lane_lock.acquire", sv)
        self.assertIn("if dest.exists():", sv)
