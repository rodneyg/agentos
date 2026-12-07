"""Nov 24 2026 GSYNC repeat: start-cell sheet_values ops with blank cells (email_reply_sla 'Email Replies!A2', 40 rows,
21 blank) were pasted without clearing, so O2 kept 'Asked for LinkedIn, Github...' and read-back failed every flush."""
import shutil, subprocess, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

class ClearBlanks(unittest.TestCase):
    def test_js(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/writer_clear_blanks.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

if __name__ == "__main__":
    unittest.main()
