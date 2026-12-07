#!/usr/bin/env python3
"""Tests for the launchd job modes of watchdog.sh (t1078u, Nov 20 2026).

Runs the real watchdog.sh against a temporary WATCHDOG_QUEUE with stub
dispatch_pass.py / capacity_guardian.py. Never touches the live queue.
"""
import os, subprocess, tempfile, time, unittest
from pathlib import Path

WATCHDOG = Path(__file__).resolve().parents[1] / "watchdog.sh"


def run(queue, mode, env_extra=None, timeout=30):
    env = dict(os.environ, WATCHDOG_QUEUE=str(queue), **(env_extra or {}))
    return subprocess.run(["/bin/zsh", str(WATCHDOG), mode], env=env, capture_output=True,
                          text=True, timeout=timeout)


class LaunchdModes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name)
        (self.q / "tools").mkdir()
        (self.q / "dispatch").mkdir()
        (self.q / "DISPATCH_ON").write_text("")
        (self.q / "dispatch_pass.py").write_text("print('T-1\\tdispatch-capacity\\tstub')\n")
        (self.q / "tools" / "capacity_guardian.py").write_text("print('watchdog\\tcapacity-tick\\tstub')\n")
        (self.q / "events.log").write_text("")

    def tearDown(self):
        self.tmp.cleanup()

    def events(self):
        return (self.q / "events.log").read_text()

    def test_dispatch_only_runs_dispatcher_and_logs_heartbeat(self):
        run(self.q, "--dispatch-only")
        ev = self.events()
        self.assertIn("dispatch-capacity", ev)
        self.assertIn("dispatcher\tlaunchd-pass", ev)
        self.assertNotIn("capacity-tick", ev)
        self.assertFalse((self.q / "dispatcher.lock").exists(), "lock released")

    def test_guardian_only_runs_guardian_and_logs_heartbeat(self):
        run(self.q, "--guardian-only")
        ev = self.events()
        self.assertIn("capacity-tick", ev)
        self.assertIn("guardian\tlaunchd-pass", ev)
        self.assertNotIn("dispatch-capacity", ev)

    def test_modes_use_separate_locks_no_duplicate_instance(self):
        # a live pid in dispatcher.lock blocks a second dispatcher but not the guardian
        lock = self.q / "dispatcher.lock"
        lock.mkdir()
        (lock / "pid").write_text(str(os.getpid()))
        run(self.q, "--dispatch-only")
        self.assertIn("dispatcher\tskip", self.events())
        self.assertNotIn("dispatch-capacity", self.events())
        run(self.q, "--guardian-only")
        self.assertIn("capacity-tick", self.events())

    def test_stale_lock_from_dead_pid_is_recovered(self):
        lock = self.q / "guardian.lock"
        lock.mkdir()
        (lock / "pid").write_text("999999")
        run(self.q, "--guardian-only")
        self.assertIn("capacity-tick", self.events())

    def test_hung_run_is_killed_after_limit(self):
        (self.q / "tools" / "capacity_guardian.py").write_text("import time\ntime.sleep(300)\n")
        start = time.time()
        res = run(self.q, "--guardian-only", {"AQ_RUN_LIMIT_SEC": "2"}, timeout=30)
        self.assertLess(time.time() - start, 15)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("guardian\thung-killed", self.events())
        out = subprocess.run(["pgrep", "-f", str(self.q)], capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, "", "no orphaned child left behind")

    def test_dispatch_never_touches_pause_flags(self):
        for flag in ("PAUSED", "MEETING_PAUSE", "HOLD"):
            (self.q / flag).write_text("x")
        run(self.q, "--dispatch-only")
        run(self.q, "--guardian-only")
        for flag in ("PAUSED", "MEETING_PAUSE", "HOLD"):
            self.assertEqual((self.q / flag).read_text(), "x")
        self.assertTrue((self.q / "DISPATCH_ON").exists())


if __name__ == "__main__":
    unittest.main()
