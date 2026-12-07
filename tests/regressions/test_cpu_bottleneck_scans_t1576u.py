"""Incident: Mini load stayed 28-42 on 12 cores and deferred work (Nov 27 2026).

capacity_guardian.retry_failures scanned every leftover T-* dir under HOME
(~10k) and read RESULT.md on each tick, so guardian passes ran 5-10 minutes
and sometimes hit the 600s hung-kill. build_monitor_brief.staged_counts
re-parsed ~8k pending-*-update.tsv copies, ran 4-5 minutes at ~90% CPU, and
read all 72 MB of events.log just to take the last 120/3000 lines. A 5-minute
refresh lock let a second brief overlap.

Guard: only recent home task dirs are inspected; pending counts are cached by
mtime; events.log is tailed; guardian niceness is set in watchdog.sh; the
brief refresh lock lasts 20 minutes.
"""
from __future__ import annotations

import datetime as dt
import os
import time
from pathlib import Path

from _rt import AQ, Base, make_task, run
import build_monitor_brief as brief
import capacity_guardian as cg
import grok_budget as gb


class CpuBottleneckScans(Base):
    def test_retry_skips_old_home_task_dirs(self):
        old_ts = time.time() - 2 * 24 * 3600
        for n in range(40):
            folder = make_task(self.home, f"T-80{n:02d}", "old-fail", result="STATUS: FAILED\n")
            os.utime(folder, (old_ts, old_ts))
            os.utime(folder / "RESULT.md", (old_ts, old_ts))
        recent = make_task(self.home, "T-8099", "new-fail", result="STATUS: FAILED\n")
        inspected = cg._iter_recent_home_task_dirs(self.home, time.time(), 6 * 3600)
        names = {p.name for p in inspected}
        self.assertIn(recent.name, names)
        self.assertFalse(any(n.startswith("T-80") and n != recent.name for n in names))

        got = []
        res = cg.retry_failures(
            self.queue,
            lambda *a: None,
            False,
            home=self.home,
            hooks={
                "retry": lambda q, f, d, dry: got.append(f.name) or True,
                "alert_fn": lambda *a, **k: None,
            },
        )
        self.assertIn(recent.name, res["retried"])
        self.assertFalse(any(name.startswith("T-80") and name != recent.name for name in res["retried"]))
        self.assertEqual(got, [recent.name])

    def test_staged_counts_cache_skips_unchanged_files(self):
        cache = self.queue / "state" / "staged-counts-board.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        folder = make_task(self.home, "T-8100", "board-rows")
        pending = folder / "pending-board-update.tsv"
        pending.write_text(
            "recorded_at_et\trow\n"
            "2026-11-26 08:00:00 EST\ta\n"
            "2026-11-27 08:00:00 EST\tb\n"
        )
        (folder / "APPLIED_AT").write_text("2026-11-26 12:00:00 EST\n")
        applied, waiting = brief.staged_counts(self.home, "board", cache_path=cache)
        self.assertEqual((applied, waiting), (1, 1))
        self.assertTrue(cache.is_file())

        reads = {"n": 0}
        real = brief._count_pending_file

        def wrapped(path):
            reads["n"] += 1
            return real(path)

        brief._count_pending_file = wrapped
        try:
            applied2, waiting2 = brief.staged_counts(self.home, "board", cache_path=cache)
        finally:
            brief._count_pending_file = real
        self.assertEqual((applied2, waiting2), (1, 1))
        self.assertEqual(reads["n"], 0)

        pending.write_text(
            "recorded_at_et\trow\n"
            "2026-11-26 08:00:00 EST\ta\n"
            "2026-11-27 08:00:00 EST\tb\n"
            "2026-11-27 09:00:00 EST\tc\n"
        )
        applied3, waiting3 = brief.staged_counts(self.home, "board", cache_path=cache)
        self.assertEqual((applied3, waiting3), (1, 2))

    def test_tail_lines_does_not_need_the_whole_file(self):
        path = self.queue / "events.log"
        # Unique prefixes so we can tell head from tail. 3 MB > default window
        # would be slow in a unit test; use a small max_bytes instead.
        lines = [f"HEAD-{i:05d} padding padding padding padding" for i in range(200)]
        lines += [f"2026-11-27 08:00:0{i} ET\twatchdog\ttail-check\trow{i}" for i in range(5)]
        path.write_text("\n".join(lines) + "\n")
        got = brief.tail_lines(path, 3, max_bytes=400)
        self.assertEqual(len(got), 3)
        self.assertTrue(all("tail-check" in line or "row" in line for line in got))
        self.assertFalse(any(line.startswith("HEAD-") for line in got))

    def test_parse_events_reads_window_from_end(self):
        path = self.queue / "events.log"
        rows = []
        for day, hour, ev in (
            ("2026-11-20", 8, "old-event"),
            ("2026-11-26", 23, "dispatch-launched"),
            ("2026-11-27", 1, "dispatch-verified"),
            ("2026-11-27", 8, "later-event"),
        ):
            rows.append(f"{day} {hour:02d}:00:00 ET\tT-1\t{ev}\tstatus=SUCCESS verdict=PASS")
        path.write_text("\n".join(rows) + "\n")
        start = dt.datetime(2026, 11, 26, 22, 0)
        end = dt.datetime(2026, 11, 27, 5, 0)
        got = cg._parse_events(self.queue, start, end)
        kinds = [r[2] for r in got]
        self.assertEqual(kinds, ["dispatch-launched", "dispatch-verified"])
        self.assertNotIn("old-event", kinds)
        self.assertNotIn("later-event", kinds)

    def test_watchdog_and_brief_refresh_are_backgrounded(self):
        wd = (AQ / "watchdog.sh").read_text()
        self.assertIn("/usr/bin/renice 15 $$", wd)
        self.assertIn("/usr/sbin/taskpolicy -b -p $$", wd)
        self.assertIn("dispatch)", wd)
        self.assertIn("/usr/bin/renice 5 $$", wd)
        # screen.sh must stay at default niceness.
        screen = (AQ / "screen.sh").read_text()
        self.assertNotIn("renice", screen)
        self.assertNotIn("taskpolicy", screen)
        gb_src = (AQ / "tools" / "grok_budget.py").read_text()
        self.assertIn("20 * 60", gb_src)
        self.assertIn('["/usr/bin/nice", "-n", "15", "/bin/bash", "-c", cmd]', gb_src)


if __name__ == "__main__":
    run()
