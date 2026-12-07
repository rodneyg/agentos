"""t1166u proof: simulate an empty headless lane (work supply and agent activity collapse), show idle detection fires
after IDLE_SECONDS, auto_refill pulls from standing sources (promote + generate), and the idle flag clears once the
lane is back at floor (recovery). Also: a refill whose sources produce nothing never stages filler."""
import datetime as dt
import sys

from _rt import Base, TOOLS

sys.path.insert(0, str(TOOLS))
import capacity_guardian as cg  # noqa: E402


def snap(live, eligible, launchable, when):
    return {"when_dt": when, "paused": False, "launchable": launchable,
            "lanes": {"headless": {"live": live, "eligible": eligible, "floor": 8}}}


class CollapseRefillRecovery(Base):
    def test_collapse_detect_refill_recover(self):
        t0 = dt.datetime(2026, 11, 23, 20, 0, tzinfo=cg.now_et().tzinfo)
        state = {}
        first = cg.idle_detect(self.queue, snap(0, 0, 0, t0), state=state, now=t0)
        self.assertIn("headless", first["idle_now"])
        self.assertTrue(first["empty_ready"] and first["need_refill"])
        later = t0 + dt.timedelta(seconds=cg.IDLE_SECONDS + 1)
        second = cg.idle_detect(self.queue, snap(0, 0, 0, later), state=state, now=later)
        self.assertIn("headless", second["idle_long"])

        calls = []
        hooks = {"promote": lambda q, lg: calls.append("promote") or {"promoted": 2, "folders": ["T-1-apply-x", "T-2-outreach-y"]},
                 "generate": lambda q, s, lg, d: calls.append("generate") or {"generated": ["T-3-expand-roles-z"]},
                 "seeds": lambda q: [], "stage_seeds": lambda q, s, d: []}
        out = cg.auto_refill(self.queue, snap(0, 0, 0, later), log=None, dry_run=True, hooks=hooks)
        self.assertEqual(calls, ["promote", "generate"])
        self.assertIn("promote:2", out["action"])
        self.assertEqual(len(out["staged"]), 3)

        recovered = later + dt.timedelta(minutes=2)
        third = cg.idle_detect(self.queue, snap(8, 3, 3, recovered), state=state, now=recovered)
        self.assertNotIn("headless", third["idle_now"])
        self.assertFalse(third["need_refill"])
        self.assertEqual(state["lanes"]["headless"]["idle_since"], 0)

    def test_empty_sources_never_stage_filler(self):
        hooks = {"promote": lambda q, lg: {}, "generate": lambda q, s, lg, d: {},
                 "seeds": lambda q: [], "stage_seeds": lambda q, s, d: []}
        out = cg.auto_refill(self.queue, snap(0, 0, 0, cg.now_et()), log=None, dry_run=True, hooks=hooks)
        self.assertEqual(out["action"], "none")
        self.assertEqual(out["staged"], [])


if __name__ == "__main__":
    import unittest
    unittest.main()
