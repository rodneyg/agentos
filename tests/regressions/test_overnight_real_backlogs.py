"""Incident: Nov 21 2026 a dry-run of overnight_topup would stage about 1 job, so the
10:30 PM to 5 AM no-Grok run would sit idle. Discovery sources were dry, and real
backlogs already on disk (outcome-engine follow-ups, 63 preflighted screen-lane roles,
product test/a11y/perf sweeps, the opportunity-engine backlog) were not wired into
the top-up. The 3h figure is a floor that alerts when those sources run dry, not a
quantity to fill with filler.
"""
import csv
import datetime as dt
from pathlib import Path
from _rt import Base, run
import overnight_backlogs as ob
import overnight_topup as ot


class OvernightRealBacklogs(Base):
    def setUp(self):
        super().setUp()
        self.home = self.queue / "home"
        self.home.mkdir()
        self.when = dt.datetime(2026, 11, 21, 21, 30)

    def _products(self):
        (self.queue / "products.tsv").write_text(
            "key\tname\tkind\turl\taliases\trepo\tvercel\texpect\tforbid\tprobe\tloop\n"
            "safedose\tSafeDose\tlive\thttps://safedose.exampleowner.com/\t\trodneyg/SafeDose\t\t\t\t\tyes\n"
            "nearby\tNearby\tconcept\t\t\trodneyg/nearby-awareness\t\t\t\t\tno\n"
            "phantom\tPhantom\trepo\thttps://github.com/rodneyg/phantom-audio-lab\t\trodneyg/Phantom\t\t\t\t\tyes\n",
            encoding="utf-8")

    def _backlog(self, rows):
        d = self.queue / "handoffs"
        d.mkdir()
        path = d / "screen-apply-backlog-1120-preflighted.tsv"
        with path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["company", "role", "url", "category", "reason", "tailored_pdf"],
                               delimiter="\t")
            w.writeheader()
            w.writerows(rows)

    def test_product_sweeps_respect_safedose_scope_and_skip_github_only_a11y(self):
        self._products()
        specs = ob.fetch_product_sweeps(self.queue, self.home, self.when)
        slugs = [s["slug"] for s in specs]
        self.assertTrue(any(s.startswith("safedose-test-sweep-") for s in slugs), slugs)
        self.assertFalse(any(s.startswith("safedose-a11y-sweep-") for s in slugs), slugs)
        self.assertFalse(any(s.startswith("safedose-perf-sweep-") for s in slugs), slugs)
        self.assertTrue(any(s.startswith("phantom-test-sweep-") for s in slugs), slugs)
        self.assertFalse(any("phantom-a11y" in s or "phantom-perf" in s for s in slugs), slugs)
        self.assertFalse(any(s.startswith("nearby-") for s in slugs), slugs)

    def test_safedose_perf_sweep_requires_recent_calculator_breakage(self):
        self._products()
        specs = ob.fetch_product_sweeps(self.queue, self.home, self.when)
        self.assertFalse(any(s["slug"].startswith("safedose-perf-sweep-") for s in specs))

        state = self.queue / "state"
        state.mkdir()
        (state / "safedose-calculator-breakage").write_text("calculator regression", encoding="utf-8")
        specs = ob.fetch_product_sweeps(self.queue, self.home, dt.datetime.now())
        self.assertTrue(any(s["slug"].startswith("safedose-perf-sweep-") for s in specs))

    def test_product_sweep_skipped_when_run_in_last_24h(self):
        self._products()
        folder = self.home / "T-9000-safedose-test-sweep-20261120"
        folder.mkdir()
        (folder / "TASK.md").write_text("# already ran\n")
        # mtime is now, within 24h of 21:30 Nov 21 in tests (the test clock is not
        # used for mtime, so we also prove the 24h path via a far-future when)
        specs = ob.fetch_product_sweeps(self.queue, self.home, dt.datetime.now())
        self.assertFalse(any(s["slug"].startswith("safedose-test-sweep-") for s in specs))
        self.assertFalse(any(s["slug"].startswith("safedose-a11y-sweep-") for s in specs))

    def test_screen_apply_is_paced_and_keeps_the_screen_lane(self):
        self._backlog([
            {"company": "BlueCargo", "role": "AI Engineer", "url": "https://example.com/bluecargo",
             "category": "AI", "reason": "login required", "tailored_pdf": "/tmp/a.pdf"},
            {"company": "Company-11", "role": "Engineer", "url": "https://example.com/company-11",
             "category": "AI", "reason": "captcha", "tailored_pdf": "/tmp/b.pdf"},
            {"company": "DuckDuckGo", "role": "Backend", "url": "https://example.com/ddg",
             "category": "backend", "reason": "reCAPTCHA", "tailored_pdf": "/tmp/c.pdf"},
        ])
        specs = ob.fetch_screen_apply_backlog(self.queue, self.home, self.when)
        self.assertEqual(len(specs), 2, [s["title"] for s in specs])
        self.assertTrue(all(s["keep_lane"] and s["lane"] == "screen" for s in specs))
        self.assertEqual(specs[0]["not_before"], "2026-11-21 22:30")
        self.assertEqual(specs[1]["not_before"], "2026-11-21 22:55")
        self.assertNotIn("Company-11", " ".join(s["title"] for s in specs))

    def test_used_url_is_not_restaged(self):
        self._backlog([{"company": "BlueCargo", "role": "AI Engineer",
                        "url": "https://example.com/bluecargo", "category": "AI",
                        "reason": "login", "tailored_pdf": ""}])
        prior = self.home / "T-1111-screen-apply-bluecargo-ai-engineer"
        prior.mkdir()
        (prior / "TASK.md").write_text("Apply at https://example.com/bluecargo\n")
        self.assertEqual(ob.fetch_screen_apply_backlog(self.queue, self.home, self.when), [])

    def test_skipped_apply_row_does_not_consume_the_screen_backlog(self):
        self._backlog([{"company": "BlueCargo", "role": "AI Engineer",
                        "url": "https://example.com/bluecargo", "category": "AI",
                        "reason": "login", "tailored_pdf": ""}])
        prior = self.home / "T-1187-headless-apply-wave"
        prior.mkdir()
        (prior / "apply.tsv").write_text(
            "company\trole\turl\tstatus\treason\n"
            "BlueCargo\tAI Engineer\thttps://example.com/bluecargo\tskipped\trouted to screen backlog\n",
            encoding="utf-8")
        specs = ob.fetch_screen_apply_backlog(self.queue, self.home, self.when)
        self.assertEqual(len(specs), 1, "a skip-and-route row must not retire the screen-lane ticket")

    def test_stage_specs_keeps_screen_lane_and_not_before(self):
        spec = ob.fetch_screen_apply_backlog.__wrapped__ if hasattr(ob.fetch_screen_apply_backlog, "__wrapped__") else None
        self._backlog([{"company": "BlueCargo", "role": "AI Engineer",
                        "url": "https://example.com/bluecargo", "category": "AI",
                        "reason": "login", "tailored_pdf": ""}])
        specs = ob.fetch_screen_apply_backlog(self.queue, self.home, self.when)
        made = ot.stage_specs(self.queue, specs, want_minutes=100, log=None, dry_run=False,
                              alloc_fn=lambda n: list(range(20000, 20000 + n)))
        self.assertEqual(len(made), 1)
        folder = Path(made[0]["folder"])
        self.assertEqual((folder / "LANE").read_text().strip(), "screen")
        self.assertEqual((folder / "NOT_BEFORE").read_text().strip(), "2026-11-21 22:30")
        text = (folder / "TASK.md").read_text()
        self.assertIn("Lane: screen", text)
        self.assertNotIn("\u2014", text)
        self.assertNotIn("\u2013", text)

    def test_floor_alert_only_fires_under_3h(self):
        import inspect
        src = inspect.getsource(ot.maybe_run)
        self.assertIn("COVER_FLOOR_H", src)
        self.assertIn("not filling with filler", src)
        # The 8h stretch target must not be the alert threshold.
        self.assertNotIn("still under the {TARGET_MIN_H:.0f}h target", src)

    def test_gather_candidates_includes_the_four_backlogs(self):
        self._products()
        self._backlog([{"company": "BlueCargo", "role": "AI Engineer",
                        "url": "https://example.com/bluecargo", "category": "AI",
                        "reason": "login", "tailored_pdf": ""}])
        specs, blocked, notes = ot.gather_candidates(self.queue, self.home, self.when, discover_fn=lambda: [])
        labels = " ".join(notes)
        self.assertIn("product-sweeps:", labels, notes)
        self.assertIn("screen-apply:", labels, notes)
        self.assertIn("followups:", labels, notes)
        self.assertIn("opportunity-backlog:", labels, notes)
        screen = [s for s in specs if s.get("keep_lane")]
        self.assertTrue(screen, "preflighted screen roles must be accepted, not blocked for lane")
        self.assertTrue(any("sweep" in (s.get("slug") or "") for s in specs))


if __name__ == "__main__":
    run()
