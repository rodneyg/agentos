#!/usr/bin/env python3
"""Tests for control_guard.py: a worker cannot forge its own verifier inputs."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import control_guard as cg  # noqa: E402


class ControlGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "T-1"
        self.dir.mkdir()
        (self.dir / "VERIFY.sh").write_text("exit 0\n")
        (self.dir / "APPROVED").write_text("Approved by: x\n")
        self.marker = Path(self.tmp.name) / "claimed" / "T-1"

    def tearDown(self):
        self.tmp.cleanup()

    def test_untouched_passes(self):
        cg.record(self.marker, self.dir)
        (self.dir / "RESULT.md").write_text("STATUS: SUCCESS\n")  # normal outputs are fine
        self.assertEqual(cg.tampered(self.marker, self.dir), [])

    def test_forged_attempt_is_caught(self):
        cg.record(self.marker, self.dir)
        (self.dir / "ATTEMPT").write_text("2\n")  # what the T-9149 worker did
        self.assertEqual(cg.tampered(self.marker, self.dir), ["ATTEMPT"])

    def test_verify_rewrite_is_logged_not_failed(self):
        # Overnight expand jobs tighten VERIFY.sh to match evidence (T-9286).
        cg.record(self.marker, self.dir)
        (self.dir / "VERIFY.sh").write_text("exit 0 # tightened or rewritten\n")
        self.assertIn("VERIFY.sh", cg.changed(self.marker, self.dir))
        self.assertEqual(cg.tampered(self.marker, self.dir), [])
        (self.dir / "VERIFY.sh").unlink()
        self.assertIn("VERIFY.sh", cg.changed(self.marker, self.dir))
        self.assertEqual(cg.tampered(self.marker, self.dir), [])

    def test_forged_approval_or_lane_is_caught(self):
        cg.record(self.marker, self.dir)
        (self.dir / "APPROVED").write_text("Approved by: forged\n")
        (self.dir / "LANE").write_text("cloud\n")
        self.assertEqual(sorted(cg.tampered(self.marker, self.dir)), ["APPROVED", "LANE"])

    def test_no_baseline_is_not_a_failure(self):
        self.assertEqual(cg.tampered(self.marker, self.dir), [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
