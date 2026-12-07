"""Nov 23 2026 8 AM: the monitor brief said Codex was exhausted until Nov 28 although Rodney reset it at 05:48 and a probe passed at 05:54.
codex_quota.clear retired CODEX_QUOTA.txt but left ALERT-CODEX-DOWN.flag. Clearing the hold must clear the alert, and the brief
reconciles any CODEX-DOWN alert that has no live hold."""
import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


class CodexAlert(Base):
    def setUp(self):
        super().setUp()
        for m in ("codex_quota", "raise_alert"):
            sys.modules.pop(m, None)
        import codex_quota
        self.cq = codex_quota
        self.flag = Path(self.queue) / "ALERT-CODEX-DOWN.flag"

    def test_stale_alert_without_hold_is_retired(self):
        self.flag.write_text("2026-11-22 15:58:52 ET\tALERT\tCodex says try again 2026-11-28 09:05 ET\n")
        self.assertTrue(self.cq.reconcile_alert(self.queue))
        self.assertFalse(self.flag.exists())
        self.assertTrue((Path(self.queue) / "ALERT-CODEX-DOWN.flag.cleared").exists())

    def test_alert_with_live_hold_stays_and_clear_retires_both(self):
        now = self.cq.now_et(None)
        self.cq.write_flag(self.queue, now + dt.timedelta(hours=2), "Codex usage limit reached", source="t", now=now)
        self.flag.write_text("x\ty\tz\n")
        self.assertFalse(self.cq.reconcile_alert(self.queue))
        self.assertTrue(self.flag.exists())
        self.assertTrue(self.cq.clear(self.queue))
        self.assertFalse(self.flag.exists())


if __name__ == "__main__":
    unittest.main()
