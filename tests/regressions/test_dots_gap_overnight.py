"""COS-44 (Nov 22 2026): Dots answered batches in 4 to 25 minutes (T-12114 8 min, T-12117 4 min) but the stager waited 45 minutes,
leaving the only idle-desktop applicant unused. Gap is now 5 minutes (Rodney t1153u: no artificial waits); the handoff runner still defers while a Dots batch has no DONE."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from _rt import Base


class DotsGap(Base):
    def test_gap_is_short_but_still_a_cooldown(self):
        import apply_stager as a
        self.assertLessEqual(a.DOTS_GAP_SEC, 20 * 60)
        q = Path(tempfile.mkdtemp()); (q / "dispatch").mkdir()
        now = dt.datetime(2026, 11, 22, 23, 0)
        (q / a.STATE_REL).write_text(json.dumps({"dots_last_epoch": now.timestamp() - 2 * 60}))
        out = a.maybe_stage_dots(q, Path(tempfile.mkdtemp()), now, dry_run=True)
        self.assertEqual(out["reason"], "dots cooldown")


if __name__ == "__main__":
    unittest.main()
