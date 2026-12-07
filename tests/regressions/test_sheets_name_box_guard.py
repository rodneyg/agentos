"""t1151u: Tasks!A1 header was overwritten ('ID' -> 'Done') by a paste after a failed name-box jump.
gotoRange must verify the target cell, and by-key writes must never touch row 1."""
import shutil, subprocess, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

class NameBoxGuard(unittest.TestCase):
    def test_js_guard(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/name_box_guard.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_row1_refusal_present(self):
        src = (REPO / "tools/sheets_code_writer.mjs").read_text()
        self.assertIn("by-key write targeted header row 1", src)

if __name__ == "__main__":
    unittest.main()
