"""Incident: Nov 21 2026 ready/ carried 29 HOLD folders and 13 RESULT folders while coverage sat at
0.07h. Two holds were decided by standing rules (stale accidental reseeds; ScreenHawk launch holds that
only wait for a public store listing plus homepage copy) but nothing re-evaluated them.
Fix: tools/hold_resolver.py cancels stale reseed holds and turns the real ScreenHawk blocker into a ticket.
"""
import os
import time
from pathlib import Path
from _rt import Base, run
import hold_resolver as hr

CWS_PUBLIC = "<html><title>ScreenHawk - Chrome Web Store</title></html>"
CWS_EMPTY = "<html><title>Chrome Web Store</title></html>"


def mk(q, name, hold, age_h=0.0):
    d = q / "ready" / name
    d.mkdir(parents=True)
    (d / "HOLD").write_text(hold + "\n")
    t = time.time() - age_h * 3600
    os.utime(d / "HOLD", (t, t))
    return d


class HoldResolver(Base):
    def test_stale_reseed_is_cancelled_fresh_one_and_other_holds_stay(self):
        stale = mk(self.queue, "T-9163-pipeline-ahead-revenue", "HOLD: accidental stale reseed by agent; under review", age_h=12)
        fresh = mk(self.queue, "T-9999-pipeline-ahead-jobs", "HOLD: accidental stale reseed by agent; under review", age_h=1)
        other = mk(self.queue, "T-1284-linkedin-alumni-safe", "LinkedIn security checkpoint hit; paused until Rodney clears it", age_h=30)
        out = hr.run(self.queue, fetch=lambda u: "")
        self.assertEqual(out["cancelled"], ["T-9163-pipeline-ahead-revenue"])
        self.assertTrue((self.queue / "cancelled" / "T-9163-pipeline-ahead-revenue" / "CANCELLED.md").is_file())
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists() and other.exists(), "only stale accidental reseeds are cancelled")

    def test_screenhawk_site_fix_staged_once_when_store_public_but_site_not_updated(self):
        mk(self.queue, "T-2097-screenhawk-free-directories-submit", "HOLD until store public", age_h=20)
        fetch = lambda u: CWS_PUBLIC if "chromewebstore" in u else "<a>Coming soon to the Chrome Web Store</a>"
        first = hr.run(self.queue, fetch=fetch)
        self.assertEqual(first["screenhawk"]["action"], "staged-site-fix")
        second = hr.run(self.queue, fetch=fetch)
        self.assertEqual(second["screenhawk"]["action"], "none", "must not stage the same ticket twice")
        names = [p.name for p in (self.queue / "next-queue").iterdir() if p.name.startswith("T-")]
        self.assertEqual(len(names), 1, names)
        self.assertTrue((self.queue / "ready" / "T-2097-screenhawk-free-directories-submit" / "HOLD").exists(),
                        "holds are not lifted by the resolver itself")

    def test_gate_rerun_staged_when_site_is_live_and_nothing_staged_when_store_not_public(self):
        mk(self.queue, "T-2098-screenhawk-awesome-chrome-pr", "HOLD until store public", age_h=20)
        none = hr.run(self.queue, fetch=lambda u: CWS_EMPTY if "chromewebstore" in u else "")
        self.assertEqual(none["screenhawk"]["action"], "none")
        fetch = lambda u: CWS_PUBLIC if "chromewebstore" in u else f"<a href='x/{hr.CWS_ITEM}'>Add to Chrome</a>"
        got = hr.run(self.queue, fetch=fetch)
        self.assertEqual(got["screenhawk"]["action"], "staged-gate-rerun")
        task = next(d for d in sorted((self.queue / "next-queue").iterdir()) if d.name.startswith("T-")) / "TASK.md"
        self.assertIn("first-time install", task.read_text())
        self.assertNotIn("\u2014", task.read_text())

    def test_wired_into_guardian_refill(self):
        import inspect
        import capacity_guardian as cg
        self.assertIn("hold_resolver", inspect.getsource(cg.auto_refill))


if __name__ == "__main__":
    run()
