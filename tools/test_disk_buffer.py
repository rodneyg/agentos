#!/usr/bin/env python3
"""Growth-based disk buffer, early cap throttle, and df history."""
from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
import sys
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import disk_guard  # noqa: E402


class DiskBufferTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = Path(self.tmp.name) / "agent-queue"
        self.queue.mkdir()
        (self.queue / "state").mkdir()
        (self.queue / "dispatch").mkdir()
        os.environ["AGENT_QUEUE"] = str(self.queue)
        disk_guard.QUEUE = self.queue
        disk_guard.FLAG = self.queue / "DISK_LOW"
        disk_guard.ALERT_LOG = self.queue / "disk-alert.log"
        disk_guard.NOTIFY_STATE = self.queue / "dispatch" / "disk-notify.state"
        disk_guard.HISTORY = self.queue / "state" / "disk-free.tsv"
        disk_guard.GROWTH_STATE = self.queue / "state" / "disk-growth.json"

    def test_floor_and_defer_unchanged(self):
        self.assertEqual(disk_guard.MIN_FREE_GIB, 10.0)
        self.assertEqual(disk_guard.LAUNCH_DEFER_GIB, 10.5)

    def test_target_formula(self):
        # 2x * 3 GiB = 6, which is below the 8 GiB minimum extra, so target is 18.
        self.assertEqual(disk_guard.target_buffer_gib(3.0), 50.0)
        # 2x * 12 GiB = 24, so target is 34.
        self.assertEqual(disk_guard.target_buffer_gib(12.0), 50.0)
        # 2x * 20 GiB = 40, so target is 50.
        self.assertEqual(disk_guard.target_buffer_gib(20.0), 50.0)
        self.assertEqual(disk_guard.target_buffer_gib(30.0), 70.0)  # growth above the reserve raises it
        self.assertEqual(disk_guard.OPERATING_MIN_GIB, 50.0)  # t1397u

    def test_cap_factor_linear_between_floor_and_target(self):
        target = 34.0
        self.assertEqual(disk_guard.cap_factor(34.0, target=target), 1.0)
        self.assertEqual(disk_guard.cap_factor(50.0, target=target), 1.0)
        self.assertEqual(disk_guard.cap_factor(10.0, target=target), 0.0)
        self.assertEqual(disk_guard.cap_factor(9.0, target=target), 0.0)
        mid = disk_guard.cap_factor(22.0, target=target)
        self.assertAlmostEqual(mid, 0.5, places=4)

    def test_apply_throttle_scales_then_hard_zero_at_floor(self):
        with mock.patch.object(disk_guard, "target_buffer_gib", return_value=34.0):
            cap, bp, meta = disk_guard.apply_disk_throttle(16, 4, free=34.0)
            self.assertEqual(cap, 16)
            self.assertEqual(bp, 4)
            self.assertFalse(meta["throttled"])
            cap, bp, meta = disk_guard.apply_disk_throttle(16, 4, free=22.0)
            self.assertEqual(cap, 8)
            self.assertEqual(bp, 2)
            self.assertTrue(meta["throttled"])
            cap, bp, meta = disk_guard.apply_disk_throttle(16, 4, free=10.0)
            self.assertEqual(cap, 0)
            self.assertEqual(bp, 0)
            cap, bp, meta = disk_guard.apply_disk_throttle(16, 4, free=9.5)
            self.assertEqual(cap, 0)
            self.assertEqual(bp, 0)
            # Between floor and target, keep at least 1 until the hard floor.
            cap, bp, meta = disk_guard.apply_disk_throttle(16, 4, free=11.0)
            self.assertGreaterEqual(cap, 1)
            self.assertLess(cap, 16)

    def test_apfs_jumps_are_not_counted_as_overnight_growth(self):
        base = dt.datetime(2026, 11, 24, 20, 0, 0)
        samples = [
            (base, 30.0),
            (base + dt.timedelta(minutes=20), 28.5),  # real 1.5
            (base + dt.timedelta(minutes=40), 10.0),  # 18.5 in 20 min: APFS jump
            (base + dt.timedelta(minutes=60), 18.0),  # recovery
            (base + dt.timedelta(hours=4), 14.0),  # real 4.0 over 3h
        ]
        summed, peak = disk_guard.filtered_growth(samples)
        self.assertLess(summed, 8.0)
        self.assertGreaterEqual(summed, 5.0)
        # Peak-to-trough must not be the raw 20 GiB APFS swing.
        self.assertLess(peak, 18.0)

    def test_compute_growth_sets_target_from_worst_night(self):
        # Two nights: a quiet 4 GiB drop and a 12 GiB drop, no APFS jumps.
        n1 = dt.datetime(2026, 11, 22, 20, 0, 0)
        n2 = dt.datetime(2026, 11, 23, 20, 0, 0)
        samples = [
            (n1, 30.0),
            (n1 + dt.timedelta(hours=6), 26.0),
            (n2, 40.0),
            (n2 + dt.timedelta(hours=8), 28.0),
        ]
        state = disk_guard.compute_growth(samples)
        self.assertAlmostEqual(state["worst_overnight_gib"], 12.0, places=2)
        self.assertEqual(state["worst_overnight_night"], "2026-11-23")
        self.assertEqual(state["target_gib"], 50.0)  # t1397u: 50 GiB operating reserve (growth-based part is 34)

    def test_history_roundtrip(self):
        when = dt.datetime(2026, 11, 25, 19, 0, 0)
        disk_guard.append_history_row(when, 16.25, 400.0, 460.0, 0.25, 34.0, "test")
        rows = disk_guard.load_history()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], 16.25)


if __name__ == "__main__":
    unittest.main()
