#!/usr/bin/env python3
"""Regression (t1146u, Nov 22 2026): 3 eligible roles waited 6 hours for a batch of 5, so the Mini submitted no
application by itself. After 90 minutes without an apply batch the stager sends a smaller batch."""
import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path.home() / "agent-queue" / "tools"))
import apply_stager as a  # noqa: E402

W = dt.datetime(2026, 11, 22, 12, 10).astimezone()


class Partial(unittest.TestCase):
    def test_recent_batch_keeps_full_size(self):
        self.assertEqual(a.batch_size_for({"last_epoch": W.timestamp() - 600}, W, 3), a.BATCH)

    def test_idle_stages_partial(self):
        self.assertEqual(a.batch_size_for({"last_epoch": W.timestamp() - 3 * 3600}, W, 3), 3)
        self.assertEqual(a.batch_size_for({}, W, 1), 1)

    def test_idle_caps_at_batch_and_empty_waits(self):
        self.assertEqual(a.batch_size_for({"last_epoch": W.timestamp() - 9999}, W, 12), a.BATCH)
        self.assertEqual(a.batch_size_for({}, W, 0), a.BATCH)


if __name__ == "__main__":
    unittest.main()
