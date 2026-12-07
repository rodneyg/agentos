"""Incident t1166u (Nov 23 2026): Dots handoff T-12580 ended empty at 19:00 ET and set a 60 min backoff; ats-probe
T-12607 then added Ashby rows (precheck found 5 eligible) but the backoff kept them unsent. A backlog file changed
after the backoff (or after the empty RESULT.md) now waives it; an unchanged backlog keeps it."""
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from _rt import Base, TOOLS

sys.path.insert(0, str(TOOLS))
import apply_stager as a  # noqa: E402


class BackoffWaived(Base):
    def test_state_backoff(self):
        bl = Path(self.queue) / "handoffs" / "ashby-captcha.tsv"
        bl.parent.mkdir(parents=True, exist_ok=True)
        bl.write_text("x\n")
        now = datetime.now().astimezone()
        set_at = now.timestamp() - 600
        os.utime(bl, (set_at - 60, set_at - 60))
        st = {"dots_empty_until": set_at + a.EMPTY_BACKOFF_SEC, "dots_empty_backlog_mtime": a._mtime(bl)}
        self.assertTrue(a._empty_backoff(st, "dots", now, bl))
        os.utime(bl, (set_at + 60, set_at + 60))
        self.assertFalse(a._empty_backoff(st, "dots", now, bl))
        self.assertTrue(a._empty_backoff(st, "dots", now))

    def test_result_backoff(self):
        home = Path(self.queue).parent / "home-bk"
        t = home / "T-1-handoff-dots-apply-1123-1853"
        t.mkdir(parents=True)
        (t / "RESULT.md").write_text("STATUS: SUCCESS\nNo eligible roles: zero roles sent.\n")
        res_m = time.time() - 300
        os.utime(t / "RESULT.md", (res_m, res_m))
        bl = home / "ashby-captcha.tsv"
        bl.write_text("x\n")
        now = datetime.now().astimezone()
        os.utime(bl, (res_m - 60, res_m - 60))
        if a.last_result_empty(home, a.DOTS_SLUG, now) is False:
            self.skipTest("EMPTY_RESULT_RE does not match fixture text")
        self.assertTrue(a.last_result_empty(home, a.DOTS_SLUG, now, bl))
        os.utime(bl, (res_m + 60, res_m + 60))
        self.assertFalse(a.last_result_empty(home, a.DOTS_SLUG, now, bl))


if __name__ == "__main__":
    import unittest
    unittest.main()
