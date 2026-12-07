"""Nov 24 2026: Tasks!I5913 read back '2026-11-24 21:00' for '2026-11-24 21:00:13' (minute display format), so the
residual op retried until quarantine. norm() compares date-times to the minute."""
import shutil, subprocess, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

class NormSeconds(unittest.TestCase):
    def test_js_norm_seconds(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/writer_norm_seconds_1124.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

if __name__ == "__main__":
    unittest.main()
