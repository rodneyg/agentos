"""t1169u: a one-range Log append at A1826 (grid 1825 rows) failed every flush with
'name-box mismatch want A1826 got A1': single-range ops skipped the beyond-grid fallback, and the
fallback trusted a got row of A1. Now shared, anchored at the last exported row, and bounded."""
import shutil, subprocess, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

class BeyondGridA1(unittest.TestCase):
    def test_js(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/writer_beyond_a1.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

if __name__ == "__main__":
    unittest.main()
