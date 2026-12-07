#!/usr/bin/env python3
"""COS-343 (Dec 4 2026) regression guard: archive growth and runaway log pollers on the Mini."""
import re
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import health_sweep as hs  # noqa: E402


class MiniStabilityGuard(unittest.TestCase):
    def test_archive_over_threshold_flags(self):
        self.assertTrue(any(i for i in hs.mini_growth_items("/nonexistent", archive_gb=31.0, ps_text="")))
        self.assertEqual(hs.mini_growth_items("/nonexistent", archive_gb=1.0, ps_text=""), [])

    def test_long_log_scan_flags(self):
        ps = "   01:31 /usr/bin/log show --last 12h --style compact\n   00:05 /usr/bin/log show --last 30m\n"
        items = hs.log_scan_items(ps)
        self.assertEqual(len(items), 1)

    def test_no_tool_scans_hours_of_unified_log(self):
        """No live tool may run `log show --last <N>h|d` (12h scans pegged the CPU)."""
        bad = []
        for path in list(TOOLS.glob("*.py")) + list(TOOLS.glob("*.sh")) + list(TOOLS.parent.glob("*.py")) + list(TOOLS.parent.glob("*.sh")):
            if path.name.startswith("test_") or path.name == "overload_experiment.py":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if re.search(r'log"?,?\s*"?show"?,?\s*"?--last"?,?\s*"?\d+[hd]\b', text) or '"12h"' in text and "/usr/bin/log" in text:
                bad.append(path.name)
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
