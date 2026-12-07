"""COS-90 Part A: Supply-decline fallback tests across Codex (headless_guard), capacity_guardian, Claude (claude_feed), and Instinct/Dots (apply_stager + handoff_runner)."""
import datetime as dt
import json
import os
import sys
from pathlib import Path

from _rt import Base, TOOLS, run
import apply_stager as astg
import capacity_guardian as cg
import claude_feed as cf
import headless_guard as hg


class SupplyDeclineFallback(Base):
    def test_1_headless_guard_tier4_fallback_fires_when_standing_exhausted(self):
        # Simulate exhausted standing sources where Tiers 1-3 return nothing
        snap = {"cap": 20, "live": 2, "free": 18, "eligible": 0, "threshold": 36, "gap": True, "deficit": 18,
                "gemini_live": 0, "gemini_cap": 0, "gemini_eligible": 0, "live_total": 2, "cloud_cap": 1,
                "cloud_live": 0, "cloud_at_cap": False, "cloud_waiting": [], "headless_eligible": [], "paused": False}
        cands = hg._supply_decline_candidates(self.queue, {"by_slug": {}, "by_key": {}}, snap, want=6)
        self.assertGreaterEqual(len(cands), 6)
        kinds = {c["decline_kind"] for c in cands}
        self.assertTrue({"qualified-lead-discovery", "qualifying-job-discovery", "conversion-analysis",
                         "product-improve-verify"}.issubset(kinds), kinds)
        for c in cands:
            self.assertTrue(hg._economic_spec(c))
            self.assertNotIn("\u2014", c["body"])
            self.assertNotIn("\u2013", c["body"])

    def test_2_capacity_guardian_detects_supply_decline_before_idle(self):
        snap = {
            "paused": False,
            "launchable": 3,
            "disk_ok": True,
            "free_gib": 50.0,
            "lanes": {
                "headless": {"cap": 20, "live": 4, "eligible": 3, "age_seconds": 0},
                "screen": {"cap": 1, "live": 0, "eligible": 0, "age_seconds": 0},
                "cloud": {"cap": 1, "live": 0, "eligible": 0, "age_seconds": 0},
                "gemini": {"cap": 0, "live": 0, "eligible": 0, "age_seconds": 0},
            },
        }
        # idle_detect must NOT mark need_refill yet (under 10m idle, launchable=3), preserving idle semantics
        idle = cg.idle_detect(self.queue, snap, state={"lanes": {}}, now=dt.datetime(2026, 11, 25, 11, 25, tzinfo=cg.ET))
        self.assertFalse(idle["need_refill"])
        # supply_decline_check MUST detect declining supply while live workers are still running
        dec = cg.supply_decline_check(self.queue, snap, now=dt.datetime(2026, 11, 25, 11, 25, tzinfo=cg.ET))
        self.assertTrue(dec["declining"])
        self.assertTrue(any("headless eligible=3" in r for r in dec["reasons"]))

    def test_3_claude_feed_fallback_when_all_24_slices_exhausted(self):
        day = "20261125"
        have = set()
        for item in cf.catalog():
            have.add(item["slug"])
        for slot in range(cf.MAX_SLICE_SLOTS):
            for key, _ in cf.GENERATOR_THEMES:
                s = f"econ-scout-{key}-consult-leads-slice-{day}" + (f"-s{slot:02d}" if slot else "")
                have.add(s)
        # Ensure mint_slices returns empty
        self.assertEqual(cf.mint_slices(have, 120, now=dt.datetime(2026, 11, 25, 11, 25, tzinfo=cf.ET)), [])
        # Tier-4 supply-decline catalog MUST still produce fresh Claude work
        items = cf._supply_decline_catalog(have, 120, now=dt.datetime(2026, 11, 25, 11, 25, tzinfo=cf.ET))
        self.assertEqual(len(items), 4)
        self.assertTrue(all(it["model"] == "claude" and it["kind"] == "economic" for it in items))

    def test_4_instinct_and_dots_alt_fallback_stages_valid_handoff_without_paths(self):
        when = dt.datetime(2026, 11, 25, 11, 25, tzinfo=cf.ET)
        (self.queue / "next-queue").mkdir(parents=True, exist_ok=True)
        (self.queue / "ready").mkdir(parents=True, exist_ok=True)
        res_i = astg.maybe_stage_alt("instinct", self.queue, self.home, when, dry_run=False)
        res_d = astg.maybe_stage_alt("dots", self.queue, self.home, when, dry_run=False)
        self.assertEqual(res_i["action"], "staged", res_i)
        self.assertEqual(res_d["action"], "staged", res_d)
        import handoff_runner as hr
        for agent, res in (("instinct", res_i), ("dots", res_d)):
            tid = res["staged"][0]
            matches = list((self.queue / "next-queue").glob(f"{tid}-handoff-{agent}-alt-*"))
            self.assertEqual(len(matches), 1, f"expected alt folder for {agent}")
            alt = json.loads((matches[0] / "HANDOFF_ALT.json").read_text())
            self.assertFalse(hr.LOCAL_PATH_RE.search(alt["body"]), alt["body"])

    def test_5_future_holiday_handoff_does_not_block_today_alt(self):
        when = dt.datetime(2026, 11, 25, 11, 30, tzinfo=cf.ET)
        due = dt.datetime(2026, 11, 26, 11, 5, tzinfo=cf.ET)
        (self.queue / "next-queue").mkdir(parents=True, exist_ok=True)
        (self.queue / "ready").mkdir(parents=True, exist_ok=True)
        blocked = self.queue / "ready" / "T-17250-handoff-instinct-holiday-leads-1126"
        blocked.mkdir()
        (blocked / "NOT_BEFORE").write_text("2026-11-26 11:00\n", encoding="utf-8")
        (blocked / "HANDOFF_ALT.json").write_text('{"agent":"instinct","category":"lead-discovery"}\n', encoding="utf-8")
        self.assertFalse(astg._startable(blocked, when))
        self.assertTrue(astg._startable(blocked, due))
        res = astg.maybe_stage_alt("instinct", self.queue, self.home, when, dry_run=False)
        self.assertEqual(res["action"], "staged", res)
        pending_due = astg._open_handoffs(self.queue, self.home, "T-*-handoff-instinct*", due)
        self.assertTrue(any(p.name == blocked.name for p in pending_due), pending_due)

    def test_6_stale_message_only_home_folder_is_not_open_handoff(self):
        when = dt.datetime(2026, 11, 25, 11, 30, tzinfo=cf.ET)
        (self.queue / "ready").mkdir(parents=True, exist_ok=True)
        stale = self.home / "T-10013-handoff-instinct-1121"
        stale.mkdir()
        (stale / "instinct-message.txt").write_text("prior message\n", encoding="utf-8")
        self.assertFalse(astg._is_real_handoff(stale))
        alt_pending = [f for f in astg._open_handoffs(self.queue, self.home, "T-*-handoff-instinct*", when) if astg._is_real_handoff(f)]
        self.assertEqual(alt_pending, [])
        real = self.queue / "ready" / "T-12000-handoff-instinct-live"
        real.mkdir()
        (real / "TASK.md").write_text("open apply handoff\n", encoding="utf-8")
        alt_pending = [f for f in astg._open_handoffs(self.queue, self.home, "T-*-handoff-instinct*", when) if astg._is_real_handoff(f)]
        self.assertTrue(any(p.name == real.name for p in alt_pending), alt_pending)
        # Apply-batch staging still treats a bare matching folder as open (COS-42 contract).
        bare = self.queue / "ready" / "T-2-handoff-dots-apply-1122-1700"
        bare.mkdir()
        dots_open = astg._open_handoffs(self.queue, self.home, "T-*-handoff-dots*", when)
        self.assertTrue(any(p.name == bare.name for p in dots_open), dots_open)


if __name__ == "__main__":
    run()
