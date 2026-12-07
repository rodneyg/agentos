"""Nov 24, 2026, 7:10 PM ET: free disk fell to 9.6 GiB (< 10 GiB floor) and dispatch deferred every launch
(headless 0/20 live) because finished test-sweep tasks kept .sweep.XXXX mkdtemp trees (26 dirs, up to 2.6 GiB)
that disk_cleanup never matched. Finished tasks' .sweep.* trees are now pruned (after the usual 2 h RESULT age),
except when a checkout inside has uncommitted work."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

QUEUE = Path(os.environ.get("AQ_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(QUEUE / "tools"))
import disk_cleanup  # noqa: E402


class SweepScratch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        q = self.home / "agent-queue"
        (q / "headless").mkdir(parents=True)
        (q / "tools").mkdir()
        disk_cleanup.HOME = self.home
        disk_cleanup.QUEUE = q
        disk_cleanup.LOG = q / "tools" / "disk-cleanup.log"

    def _task(self, name, age=3 * 3600, status="SUCCESS"):
        t = self.home / name
        t.mkdir()
        r = t / "RESULT.md"
        r.write_text(f"STATUS: {status}\n")
        past = time.time() - age
        os.utime(r, (past, past))
        return t

    def _targets(self):
        return {p for p, _ in disk_cleanup.collect_task_targets(set(), time.time(), live_paths=set())}

    def test_old_finished_sweep_tree_pruned(self):
        t = self._task("T-10373-phantom-audio-lab-test-sweep-20261121")
        d = t / ".sweep.pBK2Jk" / "browsers"
        d.mkdir(parents=True)
        (d / "b.bin").write_bytes(b"x" * 4096)
        self.assertIn(t / ".sweep.pBK2Jk", self._targets())

    def test_dirty_checkout_inside_sweep_kept(self):
        t = self._task("T-10407-safedose-landing-test-sweep-20261121", status="BLOCKED")
        repo = t / ".sweep.zLOF9g" / "repo"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "fix.txt").write_text("unpushed")
        self.assertNotIn(t / ".sweep.zLOF9g", self._targets())

    def test_unfinished_task_sweep_kept(self):
        t = self.home / "T-99999-live-sweep"
        (t / ".sweep.abc" / "x").mkdir(parents=True)
        (t / ".sweep.abc" / "x" / "f").write_bytes(b"x" * 100)
        self.assertNotIn(t / ".sweep.abc", self._targets())


if __name__ == "__main__":
    unittest.main()
