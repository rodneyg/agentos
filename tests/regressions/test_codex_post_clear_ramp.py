"""t1150u: after Codex hold is cleared, headless cap ramps at 3 for 30 minutes."""
import time
import unittest
from pathlib import Path
from _rt import Base
import sys
from pathlib import Path as _P
sys.path.insert(0, str(_P(__file__).resolve().parents[2]))
import tempfile as _tf
if len(sys.argv) < 2 or not _P(sys.argv[1]).is_dir():
    sys.argv[1:] = [_tf.mkdtemp(prefix='dp-argv-')]  # dispatch_pass reads QUEUE from argv at import


class Ramp(Base):
    def test_recent_clear_ramps(self):
        import dispatch_pass as dp
        cleared = self.queue / "CODEX_QUOTA.txt.cleared"
        cleared.write_text("CLEARED_ET=2026-11-23 05:54:13\n")
        cap, ramped = dp.post_clear_ramp_cap(20, self.queue, now=cleared.stat().st_mtime + 60)
        self.assertTrue(ramped)
        self.assertEqual(cap, 3)

    def test_old_clear_does_not_ramp(self):
        import dispatch_pass as dp
        cleared = self.queue / "CODEX_QUOTA.txt.cleared"
        cleared.write_text("CLEARED_ET=2026-11-22 00:00:00\n")
        # backdate
        past = time.time() - 121 * 60
        import os
        os.utime(cleared, (past, past))
        cap, ramped = dp.post_clear_ramp_cap(20, self.queue, now=time.time())
        self.assertFalse(ramped)
        self.assertEqual(cap, 20)

    def test_steps_up(self):
        import dispatch_pass as dp, os
        cleared = self.queue / "CODEX_QUOTA.txt.cleared"
        cleared.write_text("x")
        now = time.time()
        for mins, want in ((10, 3), (40, 5), (90, 8), (130, 20)):
            os.utime(cleared, (now - mins * 60, now - mins * 60))
            self.assertEqual(dp.post_clear_ramp_cap(20, self.queue, now=now)[0], want, mins)

    def test_no_cleared_file(self):
        import dispatch_pass as dp
        cap, ramped = dp.post_clear_ramp_cap(20, self.queue)
        self.assertFalse(ramped)
        self.assertEqual(cap, 20)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
