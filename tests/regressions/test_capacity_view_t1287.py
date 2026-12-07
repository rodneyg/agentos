"""t1287u: one strict executable-capacity view per agent. Held, not-before, not-approved and provider-out
work never counts as executable; starved = provider up + free slots + nothing eligible (replenish signal)."""
import datetime as dt, os, unittest
from _rt import Base
import capacity_view as cv
import capacity_guardian as cg
import codex_quota

class CapacityView(Base):
    def t(self, name, lane="headless", approved=True, **files):
        d = self.queue/"ready"/name; d.mkdir(parents=True)
        (d/"LANE").write_text(lane+"\n")
        if approved: (d/"APPROVED").write_text("y\n")
        (d/"ESTIMATE_MIN").write_text("30\n")
        for k, v in files.items(): (d/k).write_text(v)
        return d

    def test_strict_counts_and_metrics(self):
        now = dt.datetime(2026,11,25,10,0,tzinfo=cg.ET if hasattr(cg,"ET") else None)
        self.t("T-1-econ-a"); self.t("T-2-econ-b")
        self.t("T-3-held", HOLD="x"); self.t("T-4-later", NOT_BEFORE="2026-11-30 09:00\n"); self.t("T-5-new", approved=False)
        (self.queue/"headless-guard.log").write_text("2026-11-25 10:00 ET cap=4 live=0\n")
        v = cv.view(self.queue, now=now)
        cx = next(a for a in v["agents"] if a["agent"] == "codex")
        self.assertEqual((cx["slots"], cx["eligible_now"], cx["executable_now"]), (4, 2, 2))
        self.assertEqual(cx["held"], {"hold": 1, "not-before": 1, "not-approved": 1})
        self.assertEqual(cx["utilization"], 0.0)
        self.assertFalse(cx["starved"])
        self.assertIn("launchable now", cv.render(v))

    def test_provider_out_is_never_executable_and_empty_is_starved(self):
        now = dt.datetime(2026,11,25,10,0)
        (self.queue/"headless-guard.log").write_text("cap=4\n")
        v = cv.view(self.queue, now=now)
        cx = next(a for a in v["agents"] if a["agent"] == "codex")
        self.assertTrue(cx["starved"]); self.assertIn("codex", v["starved"])
        self.t("T-6-econ")
        codex_quota.write_flag(self.queue, codex_quota.now_et()+dt.timedelta(minutes=30), "429 Too Many Requests", source="test")
        cx = next(a for a in cv.view(self.queue, now=now)["agents"] if a["agent"] == "codex")
        self.assertEqual(cx["executable_now"], 0); self.assertTrue(cx["provider"].startswith("out"))

    def test_guardian_cli_flag(self):
        self.assertIn("--capacity", (cg.Path(cg.__file__)).read_text())

if __name__ == "__main__": unittest.main()
