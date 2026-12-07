"""Incident class: the Mini kept dipping under the 10 GiB floor (PM-005 / PM-014
on Nov 25, last dip 8.51 GiB at 5:51 PM ET) because launches ran right up to the
hard floor. Guard: defer new launches below 10.5 GiB, run cache-only cleanup,
and call mark_low only below the unchanged 10.0 GiB floor.
"""
from _rt import Base, AQ, run
import disk_guard
import disk_cleanup
import inspect
import re


class DiskLaunchDefer(Base):
    def test_floor_stays_ten_and_defer_is_ten_point_five(self):
        dp = (AQ / "dispatch_pass.py").read_text()
        dg = (AQ / "tools" / "disk_guard.py").read_text()
        self.assertRegex(dp, r"(?m)^MIN_FREE_GIB = 10(\.0)?\b")
        self.assertRegex(dg, r"(?m)^MIN_FREE_GIB = 10(\.0)?\b")
        self.assertRegex(dp, r"(?m)^LAUNCH_DEFER_GIB = 10\.5\b")
        self.assertRegex(dg, r"(?m)^LAUNCH_DEFER_GIB = 10\.5\b")
        self.assertEqual(disk_guard.MIN_FREE_GIB, 10.0)
        self.assertEqual(disk_guard.LAUNCH_DEFER_GIB, 10.5)

    def test_dispatch_defers_in_margin_and_marks_low_only_below_floor(self):
        dp = (AQ / "dispatch_pass.py").read_text()
        # Margin defer is distinct from the hard floor.
        self.assertIn("dispatch-launch-deferred", dp)
        self.assertIn("_run_cache_cleanup", dp)
        self.assertIn("cache_only=True", dp)
        # mark_low only in the free_gib < floor branch, not for the 10.0-10.5 margin.
        # A simple structural check: the margin log happens in the else of free_gib < floor.
        self.assertRegex(
            dp,
            r"if free_gib < floor:.*?disk_guard\.mark_low\(free_gib\).*?else:.*?dispatch-launch-deferred",
            re.S,
        )

    def test_helpers_agree_on_thresholds(self):
        self.assertTrue(disk_guard.below_launch_defer(10.2) if hasattr(disk_guard, "below_launch_defer") else disk_guard.LAUNCH_DEFER_GIB > 10.2)
        self.assertFalse(10.2 < disk_guard.MIN_FREE_GIB)
        self.assertTrue(10.2 < disk_guard.LAUNCH_DEFER_GIB)
        self.assertTrue(9.5 < disk_guard.MIN_FREE_GIB)
        self.assertFalse(11.0 < disk_guard.LAUNCH_DEFER_GIB)

    def test_cache_only_skips_task_targets(self):
        src = inspect.getsource(disk_cleanup.run)
        self.assertIn("cache_only", src)
        self.assertIn("[] if cache_only else collect_task_targets", src)
