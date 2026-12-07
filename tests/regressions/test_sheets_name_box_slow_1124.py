"""Nov 24 2026 10:35 PM ET GSYNC: in-grid jumps on the 5953-row Tasks tab read back 'A1' after 700 ms
(want A5953 got A1). gotoRange re-reads and retypes once before declaring a mismatch."""
import shutil, subprocess, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

class NameBoxSlow(unittest.TestCase):
    def test_js(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        for t in ("name_box_slow_1124.test.mjs", "name_box_guard.test.mjs", "writer_bykey_beyond_grid_1124.test.mjs"):
            r = subprocess.run([node, str(REPO / "tests/regressions/js" / t)], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, t + r.stdout + r.stderr)

if __name__ == "__main__":
    unittest.main()
