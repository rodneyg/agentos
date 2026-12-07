"""Boundary and error coverage for tools/clean_stale_pids.py.

The cleaner must never remove a PID file it cannot prove is stale: invalid
contents, zero, negative values, symlinks and live PIDs all stay in place, and
dry-run reports without removing anything.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _rt  # noqa: E402,F401  (puts tools/ on sys.path)

sys.modules.pop("clean_stale_pids", None)
import clean_stale_pids as csp  # noqa: E402


def dead_pid() -> int:
    """Return a PID that just exited (reaped, so os.kill(pid, 0) fails)."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


class CleanStalePidsBoundaries(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="aq-pids-"))

    def write(self, name, text):
        p = self.dir / name
        p.write_text(text, encoding="ascii")
        return p

    def test_invalid_contents_are_never_removed(self):
        bad = [self.write("empty.pid", ""), self.write("zero.pid", "0\n"),
               self.write("neg.pid", "-5\n"), self.write("word.pid", "abc\n"),
               self.write("float.pid", "12.5\n")]
        removed, live, stale = csp.clean(self.dir, apply=True)
        self.assertEqual((removed, live, stale), (0, 0, 0))
        for p in bad:
            self.assertTrue(p.exists(), p.name)

    def test_dry_run_counts_stale_but_keeps_file(self):
        p = self.write("dead.pid", f"{dead_pid()}\n")
        removed, live, stale = csp.clean(self.dir, apply=False)
        self.assertEqual((removed, live, stale), (0, 0, 1))
        self.assertTrue(p.exists())

    def test_apply_removes_stale_and_keeps_live(self):
        dead = self.write("dead.pid", f"{dead_pid()}\n")
        alive = self.write("alive.pid", f"{os.getpid()}\n")
        removed, live, stale = csp.clean(self.dir, apply=True)
        self.assertEqual((removed, live, stale), (1, 1, 1))
        self.assertFalse(dead.exists())
        self.assertTrue(alive.exists())

    def test_symlink_to_stale_pid_is_left_in_place(self):
        target_dir = Path(tempfile.mkdtemp(prefix="aq-pids-target-"))
        target = target_dir / "real.pid"
        target.write_text(f"{dead_pid()}\n", encoding="ascii")
        link = self.dir / "link.pid"
        link.symlink_to(target)
        removed, live, stale = csp.clean(self.dir, apply=True)
        self.assertEqual((removed, live, stale), (0, 0, 0))
        self.assertTrue(link.is_symlink())
        self.assertTrue(target.exists())

    def test_permission_error_counts_as_running(self):
        real_kill = csp.os.kill

        def deny(pid, sig):
            raise PermissionError

        csp.os.kill = deny
        try:
            self.assertTrue(csp.pid_is_running(1))
        finally:
            csp.os.kill = real_kill


if __name__ == "__main__":
    unittest.main(verbosity=1)
