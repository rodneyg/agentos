"""t1287u: GSYNC read-back mismatch F6126 (want "Ready (staged)", got "Done", quarantined 3x Nov 25 01:27 ET).
Board Status is monotonic in the writer; stale regressions are dropped, logged, and are not read-back failures."""
import shutil, subprocess, unittest
from pathlib import Path
from _rt import Base
import google_outbox as gob
REPO = Path(__file__).resolve().parents[2]

class StatusNeverRegress(Base):
    def test_js_monotonic(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/writer_status_monotonic.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_ready_staged_canonicalizes(self):
        self.assertEqual(gob.canon_board_status("Ready (staged)"), "Todo")
        self.assertEqual(gob.canon_board_status("queued for tonight"), "Todo")

    def test_writer_wired(self):
        src = (REPO / "tools/sheets_code_writer.mjs").read_text()
        self.assertIn("dropStatusRegressions(writes, grid, statusCol, !!op.allow_regress)", src)
        self.assertIn("status_regress_dropped", (REPO / "tools/google_outbox.py").read_text())

if __name__ == "__main__":
    unittest.main()
