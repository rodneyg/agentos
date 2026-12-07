"""PM-075 guard: a refused Claude window launch must not orphan the ticket outside ready/."""
import os, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_window_supervisor as s


class OrphanGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.q = self.tmp / "q"; (self.q / "ready").mkdir(parents=True)
        self.home = self.tmp / "home"; self.home.mkdir()
        s.HOME = self.home

    def _ticket(self, name="T-99001-test"):
        d = self.q / "ready" / name; d.mkdir()
        (d / "TASK.md").write_text("x"); (d / "APPROVED").write_text("y"); (d / "LANE").write_text("claude\n")
        return d

    def test_prepare_then_refusal_returns_to_ready(self):
        src = self._ticket()
        dest = s.prepare(src)
        self.assertTrue(dest and dest.is_dir())
        self.assertTrue(s.unprepare(self.q, dest, src.name))
        back = self.q / "ready" / src.name
        self.assertTrue(back.is_dir())
        self.assertFalse((back / "HOLD").exists())
        self.assertFalse(dest.exists())
        self.assertTrue(s.eligible(back))

    def test_own_hold_marker_dropped_but_real_hold_kept(self):
        d = self.home / "T-99002-x"; d.mkdir()
        (d / "HOLD").write_text("claude-window\n"); s._drop_own_hold(d)
        self.assertFalse((d / "HOLD").exists())
        (d / "HOLD").write_text("rodney asked\n"); s._drop_own_hold(d)
        self.assertTrue((d / "HOLD").exists())

    def test_started_folder_not_moved_back(self):
        src = self._ticket("T-99003-y"); dest = s.prepare(src)
        (dest / "claude.log").write_text("started")
        self.assertFalse(s.unprepare(self.q, dest, src.name))
        self.assertTrue(dest.is_dir())


if __name__ == "__main__":
    unittest.main()
