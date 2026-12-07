"""Incident class: the Mini kept hovering just above the 10 GiB shutdown
floor (PM-005 and later dips on Nov 25) because cleanup and a 10.5 GiB defer
only acted near the floor. Guard: a growth-based target buffer, early
decide_cap throttle, 10-minute df history, and whitelist-only queue cleanup.
"""
from _rt import Base, AQ
import disk_guard
import disk_cleanup
import inspect
import re


class DiskBufferThrottle(Base):
    def test_floor_stays_ten(self):
        self.assertEqual(disk_guard.MIN_FREE_GIB, 10.0)
        self.assertEqual(disk_cleanup.MIN_FREE_GIB, 10.0)
        dp = (AQ / "dispatch_pass.py").read_text()
        dg = (AQ / "tools" / "disk_guard.py").read_text()
        self.assertRegex(dp, r"(?m)^MIN_FREE_GIB = 10(\.0)?\b")
        self.assertRegex(dg, r"(?m)^MIN_FREE_GIB = 10(\.0)?\b")
        self.assertRegex(dp, r"(?m)^LAUNCH_DEFER_GIB = 10\.5\b")
        self.assertRegex(dg, r"(?m)^LAUNCH_DEFER_GIB = 10\.5\b")

    def test_target_is_floor_plus_max_eight_or_double_growth(self):
        self.assertEqual(disk_guard.TARGET_MIN_EXTRA_GIB, 8.0)
        self.assertEqual(disk_guard.GROWTH_MULTIPLIER, 2.0)
        self.assertEqual(disk_guard.target_buffer_gib(3.0), 50.0)
        self.assertEqual(disk_guard.target_buffer_gib(20.0), 50.0)
        self.assertEqual(disk_guard.target_buffer_gib(30.0), 70.0)  # growth above the reserve raises it
        self.assertEqual(disk_guard.OPERATING_MIN_GIB, 50.0)  # t1397u
        self.assertGreater(disk_guard.target_buffer_gib(20.0), disk_guard.LAUNCH_DEFER_GIB)

    def test_decide_cap_calls_apply_disk_throttle(self):
        src = (AQ / "dispatch_pass.py").read_text()
        decide = src.split("def decide_cap():", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("disk_guard.apply_disk_throttle", decide)
        # Hook is inside decide_cap, not a rewrite of ensure_disk_headroom launch defer.
        self.assertIn("ensure_disk_headroom", src)
        self.assertIn("dispatch-low-disk", src)

    def test_whitelist_rejects_lab_profiles_and_events_log(self):
        self.assertIn("local-agent-lab", inspect.getsource(disk_cleanup))
        src = inspect.getsource(disk_cleanup.is_queue_protected)
        self.assertIn("profiles", src)
        self.assertIn("QUEUE_LOG_NEVER_ROTATE", inspect.getsource(disk_cleanup))
        self.assertIn("events.log", disk_cleanup.QUEUE_LOG_NEVER_ROTATE)
        self.assertGreaterEqual(disk_cleanup.KEEP_SNAPSHOTS, 10)

    def test_cleanup_writes_a_dry_run_log(self):
        src = inspect.getsource(disk_cleanup.run)
        self.assertIn("write_dry_run_log", src)
        self.assertIn("collect_queue_targets", src)
