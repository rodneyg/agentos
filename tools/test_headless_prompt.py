#!/usr/bin/env python3
"""Regression (Nov 22 2026 5 AM bottleneck): headless.sh's wrapper prompt said 'never edit shared
files except locked appends', so apply agents refused apply-locks/ and resumes/ writes that
TASK.md allows (T-11543, T-11567 blocked; 0 headless applications from 736 screened rows Nov 21)."""
import re, unittest
from pathlib import Path
SH = Path(__file__).resolve().parent.parent / "headless.sh"
class T(unittest.TestCase):
    def test_prompt_allows_apply_shared_writes(self):
        line = next(l for l in SH.read_text().splitlines() if l.startswith("HL_PROMPT="))
        for frag in ("apply-locks/", "resumes/<company>-<role-slug>/", "playwright-flows/runs/", "TASK.md wins"):
            self.assertIn(frag, line)
if __name__ == "__main__":
    unittest.main()
