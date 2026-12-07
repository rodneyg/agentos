"""Incident: screen FIFO grew to 8 tickets over the cap of 3 (Nov 20 2026).

Root cause: dispatch_pass counted only screen.lock as screen load, so each 60 s pass while the
lock was momentarily free launched another screen.sh that queued a ticket.
Fix: dispatch_pass.screen_waiting_live() counts live waiting tickets; launch only while
running + waiting < cap + 1 and waiting < 3.
"""
import os
from _rt import Base, dispatch_harness, make_task, spawn_sleepers, kill_all, run


class ScreenOverTicket(Base):
    def _ticket(self, pid, n):
        (self.queue / "tickets" / f"{n:06d}-T-60{n:02d}-{pid}").write_text("x\n")

    def test_free_lock_with_waiters_does_not_launch(self):
        procs = spawn_sleepers(2)
        try:
            for i, p in enumerate(procs):
                self._ticket(p.pid, i + 1)
            make_task(self.queue / "ready", "T-6101", "screen-job", lane="screen")
            mod, events, launched, _ = dispatch_harness(self.queue, self.home)
            mod.dispatch()
            self.assertEqual([l for l in launched if l[2] == "screen.sh"], [],
                             "screen.sh launched while 2 live tickets were already waiting")
        finally:
            kill_all(procs)

    def test_idle_lane_still_launches_one(self):
        make_task(self.queue / "ready", "T-6102", "screen-job", lane="screen")
        make_task(self.queue / "ready", "T-6103", "screen-job", lane="screen")
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        mod.dispatch()
        screen = [l for l in launched if l[2] == "screen.sh"]
        self.assertEqual(len(screen), 2, f"expected one running plus one queued, got {screen}")

    def test_running_job_allows_only_one_queued(self):
        procs = spawn_sleepers(1)
        try:
            (self.queue / "screen.lock").mkdir()
            (self.queue / "screen.lock" / "pid").write_text(str(procs[0].pid))
            for n in range(3):
                make_task(self.queue / "ready", f"T-611{n}", "screen-job", lane="screen")
            mod, events, launched, _ = dispatch_harness(self.queue, self.home)
            mod.dispatch()
            self.assertEqual(len([l for l in launched if l[2] == "screen.sh"]), 1)
        finally:
            kill_all(procs)


if __name__ == "__main__":
    run()
