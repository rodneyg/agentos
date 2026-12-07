"""Nov 24 2026 7:25 PM ET: GSYNC stuck ~3 h (137 alerts, 5 quarantined Log writes): the clear-first block ran past
the Log grid end (want A1974:M2002 got A1974:M1997) and the writer refused. A bottom-clamped clear is now accepted."""
import os, shutil, subprocess, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

class ClampedClear(unittest.TestCase):
    def test_js(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/writer_clamped_clear_1124.test.mjs")], capture_output=True, text=True, timeout=60, env=os.environ.copy())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

if __name__ == "__main__":
    unittest.main()
