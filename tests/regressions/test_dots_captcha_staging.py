"""Incident COS-42 (Nov 22 2026): T-11915 found Invert, Shadeform and Webflow (Ashby, reCAPTCHA) and parked
them in the screen backlog, which needs Codex and an idle desktop, so they never moved. Dots is the standing
route for Ashby CAPTCHAs, but nothing staged Dots batches automatically. Fix: apply_stager.maybe_stage_dots
stages a deterministic Dots handoff when >=3 ashby-captcha rows are pending (runner defers while the desktop
is busy, so Rodney's desktop is never disturbed). Instinct gap shortened to 30 min (runner owns busy logic).
"""
import datetime as dt
from _rt import Base, run
import apply_stager as a


HDR = "queued_at\ttask\tcompany\trole\turl\trequisition\tstage\tanswers\troute\tstatus\n"


class DotsStaging(Base):
    def _tsv(self, n, status="pending"):
        (self.queue / "handoffs").mkdir(parents=True, exist_ok=True)
        rows = "".join(f"2026-11-22T21:00:00Z\tT-11915\tCo{i}\tRole\thttps://jobs.ashbyhq.com/c{i}/x/application\tx\trecaptcha\t\tDots\t{status}\n" for i in range(n))
        (self.queue / "handoffs" / "ashby-captcha.tsv").write_text(HDR + rows)

    def test_stages_when_three_pending_and_respects_open_ticket(self):
        self._tsv(3)
        calls = []
        import overnight_topup as ot
        real = ot.stage_specs
        ot.stage_specs = lambda q, specs, **k: calls.append(specs[0]["slug"] if isinstance(specs[0], dict) and "slug" in specs[0] else "spec") or [{"id": "T-1", "folder": str(self.queue / "ready" / "T-1-x")}]
        try:
            out = a.maybe_stage_dots(self.queue, self.home, ot.now_et(None))
            self.assertEqual(out["action"], "staged", out)
            again = a.maybe_stage_dots(self.queue, self.home, ot.now_et(None))
            self.assertEqual(again["reason"], "dots cooldown")
            (self.queue / "ready" / "T-2-handoff-dots-apply-1122-1700").mkdir(parents=True)
            third = a.maybe_stage_dots(self.queue, self.home, ot.now_et(None) + dt.timedelta(hours=2))
            self.assertTrue(third["reason"].startswith("open:"))
        finally:
            ot.stage_specs = real

    def test_waits_with_fewer_than_three(self):
        self._tsv(2)
        import overnight_topup as ot
        self.assertEqual(a.maybe_stage_dots(self.queue, self.home, ot.now_et(None))["action"], "skip")
        self.assertLessEqual(a.INSTINCT_GAP_SEC, 30 * 60)


if __name__ == "__main__":
    run()
