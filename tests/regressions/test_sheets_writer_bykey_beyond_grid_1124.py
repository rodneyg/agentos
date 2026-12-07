"""Nov 24 2026 10 PM ET GSYNC: coalesced Tasks board flushes appended a new key at A5905 while the grid ended at
row 5904; bulkByKey jumped with gotoRange (no beyond-grid fallback) and every flush failed with
'name-box mismatch want A5905 got A5904'. bulkByKey now pastes through pasteRowRun, which extends the grid."""
import shutil, subprocess, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

class ByKeyBeyondGrid(unittest.TestCase):
    def test_js_bykey_beyond_grid(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/writer_bykey_beyond_grid_1124.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

if __name__ == "__main__":
    unittest.main()
