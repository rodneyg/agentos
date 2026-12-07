"""Incident R3 (Nov 23 2026): the coalesced distribution-log write targeted Log!A1762+ while the grid ended at row
1761; the Name box cannot select past the grid ("name-box mismatch want A1762 got A1761") so Google sync never
caught up. The writer now pastes at the last grid row carrying the existing rows (paste auto-extends the grid)."""
import json
import shutil
import subprocess
import unittest
from _rt import TOOLS


class BeyondGrid(unittest.TestCase):
    def test_plan(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        js = ("import('%s').then(m=>{const g=[['h1','h2'],['x','y']];"
              "console.log(JSON.stringify([m.beyondGridPlan('A4','A2',g,1,2),m.beyondGridPlan('A2','A4',g,1,2),"
              "m.beyondGridPlan('B4','A2',g,1,2),m.beyondGridPlan('B3','B2',g,2,1)]))})" % (TOOLS / "sheets_code_writer.mjs"))
        out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        a, b, c, d = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(a, {"start": 2, "carry": [["x", "y"], ["", ""]]})  # existing row 2 kept, row 3 blank
        self.assertIsNone(b)   # inside the grid: no plan
        # Nov 26 2026 1:15 AM ET: a column mismatch ignores the stale cell and anchors at the exported grid end.
        self.assertEqual(c, {"start": 0, "carry": [["", ""], ["h1", "h2"], ["x", "y"], ["", ""]]})
        self.assertEqual(d, {"start": 2, "carry": [["y"]]})


if __name__ == "__main__":
    unittest.main()
