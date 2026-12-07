import os, sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import operating_loop as ol

class T(unittest.TestCase):
    def _q(self, hold_age_h):
        q = Path(tempfile.mkdtemp())
        f = q / "ready" / "T-1-oploop-explore-ideas-20261202"
        f.mkdir(parents=True)
        if hold_age_h is not None:
            h = f / "HOLD"; h.write_text("x")
            old = time.time() - hold_age_h * 3600
            os.utime(h, (old, old))
        return q
    spec = {"slug": "oploop-explore-ideas-20261205", "title": "Operating loop: new pathway ideas"}
    def test_active_ticket_still_blocks(self):
        self.assertIn("open duplicate", ol.pregen_check(self._q(None), self.spec, {}))
    def test_fresh_hold_blocks(self):
        self.assertIn("open duplicate", ol.pregen_check(self._q(1), self.spec, {}))
    def test_stale_hold_does_not_block(self):
        self.assertNotIn("open duplicate", ol.pregen_check(self._q(72), self.spec, {}))
if __name__ == "__main__":
    unittest.main()
