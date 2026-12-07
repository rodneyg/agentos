#!/usr/bin/env python3
"""Overnight quiet: flags are written, iMessages are skipped except MORNING-PROOF."""
from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import raise_alert as ra  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))


class QuietWindowTests(unittest.TestCase):
    def test_quiet_hours(self):
        night = dt.datetime(2026, 11, 20, 22, 0, tzinfo=ET)
        dawn = dt.datetime(2026, 11, 21, 3, 15, tzinfo=ET)
        proof = dt.datetime(2026, 11, 21, 4, 50, tzinfo=ET)
        day = dt.datetime(2026, 11, 21, 10, 0, tzinfo=ET)
        self.assertTrue(ra.overnight_quiet(night, "IDLE"))
        self.assertTrue(ra.overnight_quiet(dawn, "CAPACITY"))
        self.assertFalse(ra.overnight_quiet(proof, "MORNING-PROOF"))
        self.assertTrue(ra.overnight_quiet(proof, "IDLE"))
        self.assertFalse(ra.overnight_quiet(day, "IDLE"))

    def test_raise_alert_skips_imsg_at_night_but_writes_flag(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            imsg = q / "imsg.sh"
            imsg.write_text("#!/bin/bash\necho SENT\nexit 0\n")
            imsg.chmod(0o755)
            now = dt.datetime(2026, 11, 20, 22, 15, tzinfo=ET)
            result = ra.raise_alert(
                q, "IDLE", "live=0 floor=8", send_imsg=True,
                imsg_send=imsg, now=now,
            )
            self.assertTrue(result["wrote"])
            self.assertEqual(result["imsg"], "overnight-quiet")
            self.assertTrue((q / "ALERT-IDLE.flag").is_file())
            self.assertFalse((q / "ALERT-IDLE.imsg").exists())

    def test_morning_proof_may_imsg(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            imsg = q / "imsg.sh"
            imsg.write_text("#!/bin/bash\necho SENT\nexit 0\n")
            imsg.chmod(0o755)
            now = dt.datetime(2026, 11, 21, 4, 50, tzinfo=ET)
            result = ra.raise_alert(
                q, "MORNING-PROOF", "Morning proof ready: https://docs.google.com/spreadsheets/d/EXAMPLE_DOC_ID_06/edit", send_imsg=True,
                imsg_send=imsg, now=now,
            )
            self.assertTrue(result["wrote"])
            self.assertNotEqual(result["imsg"], "overnight-quiet")
            self.assertIn("rc=0", result["imsg"])


if __name__ == "__main__":
    unittest.main()
