"""Incident: screen FIFO rotated a live A-tier head every 60 s while a long job held the lock, and
the re-filed ticket lost its value prefix (Nov 20 2026).
Fix: screen_fifo.head_needs_skip never skips a live head while a different live pid holds the lock;
it skips only a dead head, or a live head after grace when the lock is free.
"""
import time
from _rt import Base, spawn_sleepers, kill_all, run
import screen_fifo


class FifoLiveHead(Base):
    def test_live_head_waiting_behind_running_lock_is_kept(self):
        procs = spawn_sleepers(2)
        try:
            holder, head = procs
            (self.queue / "screen.lock").mkdir()
            (self.queue / "screen.lock" / "pid").write_text(str(holder.pid))
            name = f"A-000001-T-6701-{head.pid}"
            (self.queue / "tickets" / name).write_text("x\n")
            now = time.time()
            screen_fifo.head_needs_skip(self.queue, grace_sec=60, now=now)
            h, skip, why = screen_fifo.head_needs_skip(self.queue, grace_sec=60, now=now + 3600)
            self.assertFalse(skip, why)
        finally:
            kill_all(procs)

    def test_dead_head_is_skipped(self):
        name = "A-000001-T-6702-999999"
        (self.queue / "tickets" / name).write_text("x\n")
        h, skip, why = screen_fifo.head_needs_skip(self.queue)
        self.assertTrue(skip, why)


if __name__ == "__main__":
    run()
