"""Incident class: disk ran low while jobs kept launching (rule: keep 10 GB free, raised from 5 GiB on
Nov 20 10:50 AM ET). Guard: dispatch_pass and disk_guard agree on 10 GiB, and disk_guard marks low
below it without launching anything.
"""
import os
from _rt import Base, AQ, run


class DiskHeadroom(Base):
    def test_floor_is_ten_gib_everywhere(self):
        import re
        dp = (AQ / "dispatch_pass.py").read_text()
        dg = (AQ / "tools" / "disk_guard.py").read_text()
        self.assertRegex(dp, r"(?m)^MIN_FREE_GIB = 10(\.0)?\b")
        self.assertRegex(dg, r"(?m)^MIN_FREE_GIB = 10(\.0)?\b")

    def test_disk_guard_flags_low(self):
        os.environ["AGENT_QUEUE"] = str(self.queue)
        import importlib, disk_guard
        importlib.reload(disk_guard)
        low, free, _ = disk_guard.sync(free=4.0, do_notify=False)
        self.assertTrue(low)
        self.assertTrue((self.queue / "DISK_LOW").exists())
        low, free, _ = disk_guard.sync(free=40.0, do_notify=False)
        self.assertFalse(low)


if __name__ == "__main__":
    run()
