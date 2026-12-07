"""t1169u: Jobs rows appended with a label key and a different URL value wrote both into the URL
cell, so read-back failed every time. The writer now appends the URL value and can find the row by it."""
import shutil, subprocess, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

class KeyColumn(unittest.TestCase):
    def test_js_keycol(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/writer_keycol.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_append_uses_key_field_value(self):
        src = (REPO / "tools/sheets_code_writer.mjs").read_text()
        self.assertIn("writes.push([rowNum, kc + 1, kv ?? key])", src)

if __name__ == "__main__":
    unittest.main()
