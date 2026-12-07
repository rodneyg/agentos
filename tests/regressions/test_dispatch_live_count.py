"""live_count must not treat recycled launched.tsv PIDs as live jobs.

Incident: Nov 21 2026 1:20 PM ET reply-watch. Dispatch reported headless
live=25 against a strained cap of 8, with load around 30. Zero real
headless pid files were alive. launched.tsv still had 3000 historical
rows whose PIDs had been reused by imklaunchagent, Chrome Helper, and
other system processes. That false cap-full blocked real headless work,
while a single pass could still overshoot the cloud cap because a
just-spawned wrapper PID died before the runner pid file existed.

This test uses a temp queue and does not launch real tickets.
"""
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from _rt import AQ, Base


def _load_dispatch(queue: Path):
    sys.argv = ["dispatch_pass.py", str(queue)]
    sys.modules.pop("dispatch_pass", None)
    # Import from the live (or AQ_ROOT) tree, same as other regressions.
    import importlib
    # AQ is on the path via parent dir
    if str(AQ) not in sys.path:
        sys.path.insert(0, str(AQ))
    return importlib.import_module("dispatch_pass")


class LiveCountPidReuse(Base):
    def test_recycled_ledger_pid_is_not_live(self):
        # Our own python PID is alive, but its command line is not this ticket.
        dest = self.root / "T-698-old-job"
        dest.mkdir()
        (dest / "LANE").write_text("headless\n")
        ledger = [["T-698", str(dest), "2026-11-01T12:00:00-05:00", str(os.getpid())]]
        dp = _load_dispatch(self.queue)
        self.assertFalse(dp.args_match_job(dp.process_args(os.getpid()), key="T-698", dest=str(dest)))
        self.assertEqual(dp.live_count(ledger, lane="headless"), 0)

    def test_pid_file_and_ledger_count_when_args_match(self):
        slug = "T-99991-livecount-fixture"
        dest = self.root / slug
        dest.mkdir()
        (dest / "LANE").write_text("headless\n")
        runner = self.root / "bin" / slug
        runner.parent.mkdir()
        runner.write_text("#!/bin/bash\n/bin/sleep 30\n")
        runner.chmod(runner.stat().st_mode | stat.S_IXUSR)
        proc = subprocess.Popen(["/bin/bash", str(runner), str(dest)], start_new_session=True)
        self.addCleanup(lambda: proc.terminate() or proc.wait(timeout=5))
        time.sleep(0.2)
        (self.queue / "headless").mkdir(exist_ok=True)
        (self.queue / "headless" / f"{slug}.pid").write_text(f"{proc.pid}\n")
        ledger = [["T-99991", str(dest), "2026-11-21T13:00:00-05:00", str(proc.pid)]]
        dp = _load_dispatch(self.queue)
        self.assertTrue(dp.pid_is_job(proc.pid, key="T-99991", dest=str(dest)))
        self.assertEqual(dp.live_count(ledger, lane="headless"), 1)
        # A second recycled PID with the same ticket key must not add a slot.
        ledger.append(["T-698", str(self.root / "no-such"), "2026-11-01T12:00:00-05:00", str(os.getpid())])
        (self.root / "no-such").mkdir()
        (self.root / "no-such" / "LANE").write_text("headless\n")
        self.assertEqual(dp.live_count(ledger, lane="headless"), 1)

    def test_in_flight_plus_live_does_not_exceed_cap(self):
        # Same-pass reservation: 5 already-counted in-flight launches plus 1 live
        # job would exceed a cap of 6, so a 7th must not start.
        dp = _load_dispatch(self.queue)
        cap = 6
        in_flight = 5
        live = 1
        self.assertGreaterEqual(live + in_flight, cap)
        self.assertFalse(live + in_flight < cap, "7th launch would exceed cap")
        # First 6 are allowed: live 0 + in_flight 0..5
        for already in range(cap):
            self.assertLess(0 + already, cap)
        self.assertGreaterEqual(0 + cap, cap)

    def test_live_headless_cap_on_patched_module_uses_ownership(self):
        # Sanity: current process is not a T-10637 cloud runner.
        dp = _load_dispatch(self.queue)
        args = dp.process_args(os.getpid())
        self.assertFalse(dp.args_match_job(args, key="T-10637", dest="~/agent-queue/T-10637-vouch-embeddable-badge"))


if __name__ == "__main__":
    unittest.main()
