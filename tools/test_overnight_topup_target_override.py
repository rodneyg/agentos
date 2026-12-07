#!/usr/bin/env python3
"""target_override keeps a 5 AM wave at 8 hours even when only 2 hours remain until 7 AM."""
from __future__ import annotations
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import overnight_topup as ot

ET = dt.timezone(dt.timedelta(hours=-5))


class TargetOverrideTests(unittest.TestCase):
    def test_5am_override_keeps_eight_hours(self):
        when = dt.datetime(2026, 11, 21, 5, 10, tzinfo=ET)
        self.assertLess(ot.target_hours(when), 8.0)
        root = Path(tempfile.mkdtemp(prefix="topup-override-"))
        (root / "dispatch").mkdir()
        (root / "next-queue").mkdir()
        (root / "ready").mkdir()
        # Force short current coverage; maybe_run should use override 8.0 as target.
        called = {}
        orig = ot.staged_minutes
        ot.staged_minutes = lambda *a, **k: (100, 2)  # ~0.2h at cap 8
        try:
            result = ot.maybe_run(
                root, dry_run=True, force=True, now=when, cap=8,
                write_marker_flag=False, target_override=8.0,
                discover_fn=lambda: [],
            )
        finally:
            ot.staged_minutes = orig
        self.assertEqual(result["target_hours"], 8.0)
        # It will try to stage (or shortfall-alert) because coverage is tiny.
        self.assertIn(result["action"], {"topup", "shortfall", "skip", "at-target"})
        if result["action"] == "at-target":
            self.fail("0.2h coverage should not be at-target for an 8h override")


if __name__ == "__main__":
    unittest.main()
