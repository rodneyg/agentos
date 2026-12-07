"""t1287u rehearsal boundaries on a simulated clock: Gemini back Nov 28 06:32, Codex weekly reset (no longer
gates anything), midnight rollover of the Claude feed slices, and the 05:00 morning report built from the
night's events (window, counts, idempotent marker). Sandbox only; nothing is published or sent."""
import datetime as dt
import unittest
from _rt import Base
import capacity_guardian as cg
import claude_feed as cf
import codex_quota as cq
import gemini_quota as gq

ET = cf.ET


class Boundaries(Base):
    def test_gemini_returns_at_reset(self):
        (self.queue / "GEMINI_QUOTA.txt").write_text("RESET_ET=2026-11-28 06:32:11\nREASON=quota\n")
        self.assertTrue(gq.is_blocked(self.queue, now=dt.datetime(2026, 11, 28, 6, 31))[0])
        self.assertFalse(gq.is_blocked(self.queue, now=dt.datetime(2026, 11, 28, 6, 33))[0])

    def test_codex_open_across_weekly_reset(self):
        for used in (97.0, 3.0):  # Sun 23:00 near the top, Mon 06:00 after the 05:53 reset
            lim = {"primary": {"used_percent": used, "window_minutes": 10080, "resets_at": 1796032380}}
            ok, why = cq.budget_allows(self.queue, 3, limits=lim)
            self.assertTrue(ok, why)

    def test_codex_comment_matches_behavior(self):
        src = open(cq.__file__).read()
        self.assertNotIn("Allocation now spends the REAL weekly window", src)
        self.assertIn("backs off only on a real provider error", src)

    def test_midnight_rollover_gives_fresh_slices(self):
        wed = cf.mint_slices(set(), 240, now=dt.datetime(2026, 11, 25, 23, 50, tzinfo=ET))
        have = {i["slug"] for i in wed}
        for slot in range(cf.MAX_SLICE_SLOTS):  # Wednesday fully exhausted (the live 09:53 state)
            have |= {i["slug"] for i in cf.mint_slices(have, 10**4, now=dt.datetime(2026, 11, 25, 23, 50, tzinfo=ET))}
        self.assertEqual(cf.mint_slices(have, 240, now=dt.datetime(2026, 11, 25, 23, 55, tzinfo=ET)), [])
        thu = cf.mint_slices(have, 240, now=dt.datetime(2026, 11, 26, 0, 5, tzinfo=ET))
        self.assertTrue(thu and all("-20261126" in i["slug"] for i in thu))

    def test_morning_report_from_night_events(self):
        lines = []
        t = dt.datetime(2026, 11, 25, 22, 0)
        while t < dt.datetime(2026, 11, 26, 5, 0):
            lines.append(f"{t:%Y-%m-%d %H:%M:%S} ET\t-\tdispatch-capacity\tlive=6 cap=8")
            t += dt.timedelta(minutes=5)
        lines += ["2026-11-25 23:00:00 ET\tT-1\tdispatch-launched\tx",
                  "2026-11-25 23:40:00 ET\tT-1\tdispatch-verified\tverdict=PASS status=SUCCESS"]
        (self.queue / "events.log").write_text("\n".join(lines) + "\n")
        now = dt.datetime(2026, 11, 26, 5, 0, tzinfo=ET)
        rep = cg.build_morning_proof(self.queue, now=now, docs_fn=lambda *a, **k: [])
        self.assertEqual((rep["launched"], rep["verified"]), (1, 1))
        self.assertGreater(rep.get("busy_pct_live_gt_2") or 0, 90)
        self.assertEqual(cg.maybe_morning_proof(self.queue, None, True, now=dt.datetime(2026, 11, 26, 6, 0, tzinfo=ET))["action"], "skip")


if __name__ == "__main__":
    unittest.main()
