"""Follow-up to the Nov 27 2026 Mini CPU work (t1576u).

headless.sh and run_with_timeout must start job subprocesses at nice 10 with
taskpolicy -b, and cap jest/expo/metro workers at 2, so one web build cannot
push 1-minute load into the 50s. events.log rotation must archive a compressed
full copy and keep a live tail with no line loss.
"""
from __future__ import annotations

import gzip
import os
from pathlib import Path

from _rt import AQ, Base, make_task, run
import rotate_events_log as rot
import run_with_timeout as rwt


class HeadlessNiceAndEventsRotate(Base):
    def test_headless_script_nices_and_caps_workers(self):
        src = (AQ / "headless.sh").read_text()
        self.assertIn('JEST_MAX_WORKERS="${JEST_MAX_WORKERS:-2}"', src)
        self.assertIn('METRO_MAX_WORKERS="${METRO_MAX_WORKERS:-2}"', src)
        self.assertIn("UV_THREADPOOL_SIZE", src)
        self.assertIn("/usr/bin/renice 10 $$", src)
        self.assertIn("/usr/sbin/taskpolicy -b -p $$", src)
        self.assertIn("run_niced", src)
        self.assertIn("/usr/sbin/taskpolicy -b /usr/bin/nice -n 10 /usr/bin/python3", src)
        # The screen runner stays at default niceness.
        screen = (AQ / "screen.sh").read_text()
        self.assertNotIn("renice 10", screen)
        self.assertNotIn("JEST_MAX_WORKERS", screen)

    def test_run_with_timeout_caps_non_screen_env_only(self):
        base = {"PATH": "/usr/bin", "JOB_TIMEOUT_APPLIED": "1"}
        env = rwt.headless_worker_env(base)
        self.assertEqual(env["JEST_MAX_WORKERS"], "2")
        self.assertEqual(env["METRO_MAX_WORKERS"], "2")
        self.assertEqual(env["UV_THREADPOOL_SIZE"], "2")
        # Explicit values are preserved.
        env2 = rwt.headless_worker_env({**base, "JEST_MAX_WORKERS": "8"})
        self.assertEqual(env2["JEST_MAX_WORKERS"], "8")
        src = Path(rwt.__file__).read_text()
        self.assertIn('if lane != "screen":', src)
        self.assertIn("background_process(proc.pid, nice=10)", src)
        self.assertIn('env = headless_worker_env(env)', src)

    def test_events_log_rotate_keeps_every_line(self):
        queue = self.queue
        live = queue / "events.log"
        lines = [
            f"2026-11-2{d} {h:02d}:{m:02d}:00 ET\twatchdog\trotate-test\trow-{d:02d}-{h:02d}-{m:02d}"
            for d in (0, 1)
            for h in range(24)
            for m in range(0, 60, 5)
        ]
        # 2 days * 24h * 12 = 576 unique lines
        payload = "\n".join(lines) + "\n"
        live.write_text(payload)
        original = set(lines)
        result = rot.maybe_rotate(
            queue,
            min_bytes=100,
            keep_bytes=800,
            cooldown_sec=0,
            force=True,
        )
        self.assertEqual(result.get("action"), "rotated", result)
        archive = Path(result["archive"])
        self.assertTrue(archive.is_file())
        self.assertTrue(str(archive).endswith(".gz"))
        with gzip.open(archive, "rt", encoding="utf-8") as fh:
            archived = [ln.rstrip("\n") for ln in fh if ln.strip()]
        live_lines = [ln for ln in live.read_text().splitlines() if ln.strip()]
        # Archive has the full pre-rotation history. Live has only a tail.
        self.assertEqual(set(archived), original)
        self.assertLess(len(live_lines), len(lines))
        self.assertTrue(set(live_lines).issubset(original))
        self.assertEqual(live_lines, lines[-len(live_lines):])
        # A windowed reader can still see early lines from the archive.
        import datetime as dt
        got = rot.read_window_lines(
            queue,
            dt.datetime(2026, 11, 20, 0, 0),
            dt.datetime(2026, 11, 20, 1, 0),
        )
        self.assertTrue(any("row-00-00-00" in ln for ln in got))
        self.assertTrue(any("row-00-01-00" in ln for ln in got))
        # Undersized logs are left alone.
        small = self.queue / "events-small"
        # maybe_rotate looks at queue/events.log, already rotated and small
        # compared to a large threshold.
        again = rot.maybe_rotate(queue, min_bytes=10_000_000, keep_bytes=800, cooldown_sec=0)
        self.assertEqual(again.get("action"), "skipped")

    def test_watchdog_calls_rotator(self):
        src = (AQ / "watchdog.sh").read_text()
        self.assertIn("rotate_events_log.py", src)


if __name__ == "__main__":
    run()
