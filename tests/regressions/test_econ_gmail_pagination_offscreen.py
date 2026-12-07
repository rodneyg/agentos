#!/usr/bin/env python3
"""Regression (t1146u, Nov 22 2026): Gmail days with more than 50 rows stopped at page 1.

The headless profile viewport is 800 px wide, Gmail drew "Next results" at x=801 (off screen), Playwright's click
timed out and econ_refresh logged "read 50 of many (pagination did not finish)", so gmail never refreshed and
data-health stayed stale. The reader must set a wide viewport and fall back to synthetic mouse events. Live proof:
in:sent for 2026-11-20 read 111 of 111 over 3 pages.
"""
import re
import subprocess
import unittest
from pathlib import Path

SRC = (Path.home() / "agent-queue" / "tools" / "econ_fetch_google.mjs").read_text()


class Pagination(unittest.TestCase):
    def test_wide_viewport_before_reading(self):
        self.assertRegex(SRC, r"setViewportSize\(\{ width: 1[0-9]{3,}")

    def test_synthetic_click_fallback(self):
        self.assertIn("dispatchEvent(new MouseEvent(t", SRC)
        self.assertRegex(SRC, r"\['mousedown', 'mouseup', 'click'\]")

    def test_fallback_only_for_enabled_next_button(self):
        self.assertGreaterEqual(len(re.findall(r'Next results"\]:not\(\[aria-disabled="true"\]\)', SRC)), 2)

    def test_syntax_ok(self):
        r = subprocess.run(["node", "--check", str(Path.home() / "agent-queue" / "tools" / "econ_fetch_google.mjs")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
