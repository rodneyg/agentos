"""Incident COS-43 (Nov 22 2026): overnight_topup staged T-12091 (a Codex headless discovery spec) at 17:38 while
Codex was held to Nov 28; it was DEFERRED at once. Work that cannot execute is no longer scheduled; Codex-free
runner slugs (Instinct/Dots handoffs, outreach sends) still stage."""
import datetime as dt
from zoneinfo import ZoneInfo
from _rt import Base, run


class TopupCodexHeld(Base):
    def test_codex_lane_specs_skipped_codex_free_kept(self):
        import codex_quota
        import overnight_topup as ot
        codex_quota.write_flag(self.queue, codex_quota.now_et() + dt.timedelta(days=3), "limit")
        specs = [ot._spec(slug="topup-discover-x", title="t", purpose="p", outcome="o", verify="v", estimate=20, keys=["k1"],
                          source="s", extra="", category="discovery", lane="headless", model="m", area="a", value="C", score=1, kind="system"),
                 ot._spec(slug="ada-outreach-send-1122-1741", title="t", purpose="p", outcome="o", verify="v", estimate=20, keys=["k2"],
                          source="s", extra="", category="outreach", lane="headless", model="m", area="a", value="A", score=4, kind="system")]
        logs = []
        out = ot.stage_specs(self.queue, specs, want_minutes=10 ** 6, log=lambda *a: logs.append(a), dry_run=True,
                             alloc_fn=lambda n: list(range(9000, 9000 + n)),
                             # pinned: outreach send specs are skipped outside 8:00-20:00 ET, so a
                             # wall-clock run after 8 PM failed nightly (t1392u)
                             when=dt.datetime(2026, 12, 1, 10, 0, tzinfo=ZoneInfo("America/Detroit")))
        slugs = [x.get("slug") for x in out]
        self.assertEqual(len(out), 1, out)
        self.assertIn("ada-outreach-send", str(slugs[0]))
        self.assertTrue(any("codex-held-skip" in str(a) for a in logs))


if __name__ == "__main__":
    run()
