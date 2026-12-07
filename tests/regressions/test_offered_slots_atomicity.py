"""COS-90 Part C: Scheduling atomicity and 5-minute live calendar refresh before offer/booking."""
import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from _rt import Base, run
import offered_slots as os_mod


NOW = os_mod.now_et("2026-11-25 10:30")
TARGET_SLOT = "2026-12-01 11:00"


def _write_cal(q: Path, fetched: dt.datetime, busy=None):
    p = q / "state" / "calendar-busy.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"fetched_at": os_mod.fmt(fetched), "busy": busy or []}), encoding="utf-8")


class OfferedSlotsAtomicity(Base):
    def test_two_agents_race_reserve_only_one_wins(self):
        _write_cal(self.queue, NOW)
        barrier = threading.Barrier(2)

        def racer(agent, person, thread):
            barrier.wait(timeout=5)
            return os_mod.reserve(
                self.queue, person, thread, "email", agent, [TARGET_SLOT], now=NOW
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(racer, "codex", "Alice <contact-381e9b6e@example.com>", "th-a")
            f2 = pool.submit(racer, "claude", "Bob <contact-58db0097@example.com>", "th-b")
            r1, r2 = f1.result(timeout=10), f2.result(timeout=10)

        wins = [r[0] for r in (r1, r2)]
        self.assertEqual(wins.count(True), 1, f"exactly one agent must win: {(r1, r2)}")
        self.assertEqual(wins.count(False), 1, f"exactly one agent must be blocked: {(r1, r2)}")
        rows = os_mod.read(self.queue / "state" / "offered_slots.tsv", os_mod.SLOTS_COLS)
        self.assertEqual(len(rows), 1)

    def test_two_subprocesses_race_pick_only_one_wins(self):
        _write_cal(self.queue, NOW)
        env = dict(os.environ, AQ_ROOT=str(self.queue), AQ_SCHED_NOW=os_mod.fmt(NOW), AQ_CALENDAR_NO_AUTO_REFRESH="1")
        tool = str(Path(os_mod.__file__).resolve())
        p1 = subprocess.Popen(
            [sys.executable, tool, "--queue", str(self.queue), "pick", "--person", "Alice <contact-381e9b6e@example.com>", "--slot", TARGET_SLOT],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )
        p2 = subprocess.Popen(
            [sys.executable, tool, "--queue", str(self.queue), "pick", "--person", "Bob <contact-58db0097@example.com>", "--slot", TARGET_SLOT],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )
        o1, _ = p1.communicate(timeout=10)
        o2, _ = p2.communicate(timeout=10)
        rcs = sorted([p1.returncode, p2.returncode])
        self.assertEqual(rcs, [0, 3], f"expected [0, 3], got {rcs}: o1={o1}, o2={o2}")
        rows = os_mod.read(self.queue / "state" / "offered_slots.tsv", os_mod.SLOTS_COLS)
        self.assertEqual(len(rows), 1)

    def test_calendar_refreshed_when_older_than_5_min(self):
        # 6 minutes old -> must trigger live refresh before offer AND before booking
        stale_ts = NOW - dt.timedelta(minutes=6)
        _write_cal(self.queue, stale_ts, busy=[])
        refreshes = []

        def fake_refresh(q, now):
            refreshes.append(now)
            # Live calendar reveals a newly booked conflict!
            _write_cal(q, now, busy=[{
                "start": "2026-12-01 11:00",
                "end": "2026-12-01 11:30",
                "summary": "Surprise Investor Call",
            }])

        ok, problems = os_mod.reserve(
            self.queue, "Cara <contact-28ad82b3@example.com>", "th-c", "email", "codex", [TARGET_SLOT],
            now=NOW, refresh_fn=fake_refresh
        )
        self.assertEqual(len(refreshes), 1, "must refresh when calendar-busy.json > 5 min old")
        self.assertFalse(ok)
        self.assertIn("Surprise Investor Call", str(problems))

        # Also test pick() refreshes when > 5 min old
        _write_cal(self.queue, stale_ts, busy=[])
        refreshes.clear()
        ok_pick, why_pick = os_mod.pick(self.queue, "Cara <contact-28ad82b3@example.com>", TARGET_SLOT, now=NOW, refresh_fn=fake_refresh)
        self.assertEqual(len(refreshes), 1)
        self.assertFalse(ok_pick)
        self.assertTrue(any("Surprise Investor Call" in w for w in why_pick))

    def test_calendar_within_5_min_skips_refresh(self):
        fresh_ts = NOW - dt.timedelta(minutes=4)
        _write_cal(self.queue, fresh_ts, busy=[])
        refreshes = []
        ok, problems = os_mod.reserve(
            self.queue, "Dan <contact-be806cad@example.com>", "th-d", "email", "codex", [TARGET_SLOT],
            now=NOW, refresh_fn=lambda q, n: refreshes.append(n)
        )
        self.assertTrue(ok, problems)
        self.assertEqual(refreshes, [])


if __name__ == "__main__":
    run()
