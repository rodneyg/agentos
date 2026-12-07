"""t1169u: docs_sync splits long lessons into '<head> (part N)' chunks; the docs writer's dedupe marker was the
first line cut to 80 chars, so part 2 matched part 1 and was reported 'already present' without landing."""
import shutil, subprocess, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]

class DocsMarker(unittest.TestCase):
    def test_js(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/docs_marker.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

if __name__ == "__main__":
    unittest.main()
