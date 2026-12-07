"""Boundary coverage for the screen-only meeting launch cap."""
import sys
import tempfile
import unittest
from pathlib import Path

from _rt import AQ, Base


def load_dispatch(queue):
    sys.argv = ["dispatch_pass.py", str(queue)]
    sys.modules.pop("dispatch_pass", None)
    if str(AQ) not in sys.path:
        sys.path.insert(0, str(AQ))
    import importlib
    return importlib.import_module("dispatch_pass")


class MeetingHeadlessCapTests(Base):
    def setUp(self):
        super().setUp()
        self.dp = load_dispatch(self.queue)

    def test_no_meeting_hold_preserves_cap(self):
        self.assertEqual(self.dp.meeting_headless_cap(12), 12)

    def test_meeting_hold_defaults_to_four(self):
        (self.queue / "MEETING_SCREEN_HOLD").touch()
        self.assertEqual(self.dp.meeting_headless_cap(12), 4)

    def test_configured_cap_clamps_request_and_never_goes_below_zero(self):
        (self.queue / "MEETING_SCREEN_HOLD").touch()
        (self.queue / "MEETING_CAP").write_text("2\n")
        self.assertEqual(self.dp.meeting_headless_cap(12), 2)
        self.assertEqual(self.dp.meeting_headless_cap(1), 1)
        (self.queue / "MEETING_CAP").write_text("-3\n")
        self.assertEqual(self.dp.meeting_headless_cap(12), 0)

    def test_malformed_cap_uses_default(self):
        (self.queue / "MEETING_SCREEN_HOLD").touch()
        (self.queue / "MEETING_CAP").write_text("invalid\n")
        self.assertEqual(self.dp.meeting_headless_cap(12), 4)


if __name__ == "__main__":
    unittest.main()
