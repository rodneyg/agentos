"""Incident: Nov 21-22 2026 overnight (Mini Autonomy Diagnostic). 115 of 300 launches were
pipeline-ahead batch hunts and 109 of them staged nothing: every stream re-hunted the same narrow
angle every 5 to 10 minutes. All 13 discover_expand sources showed 'exhausted (resting)' because
each job source was one fixed feed and a flat 6 h rest hid new items (hunt-evidence had 23 new
candidates, github-bounty 2, while resting). Eligible work fell to 6 of 20 slots.

Fix: per-stream zero-yield backoff (exponential, capped, never permanent) and rotation to a
materially different angle with stable DS-HUNT-* ids recorded in opportunity-yield.tsv (zero runs
included); exponential source rest that lifts when local inputs change; wider job feeds plus
Jobicy, Himalayas and Working Nomads; job filters (pay >= $170K when listed, no required degree,
no intro video, Company-05 and Company-06 excluded); hourly jobs sweep; per-lane supply measurement.
"""
import os
import time
from pathlib import Path
from _rt import Base, make_task, run
import pipeline_ahead as pa
import discover_expand as de
import discovery_strategies as ds
import lane_supply


def hunt(home, num, stream, first_line, age_min, angle=""):
    mid = f"{stream}-{angle}" if angle else stream
    d = Path(home) / f"T-{num}-pipeline-ahead-{mid}-0700"
    (d / "evidence").mkdir(parents=True)
    (d / "RESULT.md").write_text(f"STATUS: SUCCESS\n\n{first_line}\n", encoding="utf-8")
    t = time.time() - age_min * 60
    os.utime(d / "RESULT.md", (t, t))
    return d


class YieldParsing(Base):
    def test_real_result_phrasings(self):
        cases = {
            "0 new clean items; 0 tickets staged.": 0,
            "New deduplicated items: 0. Tickets staged: 0.": 0,
            "One new, weak buyer-evidence candidate identified; zero tickets staged.": 1,
            "Two new requisition leads recorded; zero follow-on tickets staged.": 2,
            "Screened four source queries; found 0 clean targets and staged 0 tickets.": 0,
            "Empty search: no new, deduplicated eligible item was established. No tickets staged.": 0,
            "New items: 5. Tickets staged: 0": 5,
        }
        for text, want in cases.items():
            self.assertEqual(pa.staged_count(text, 11000), want, text)
        self.assertIsNone(pa.staged_count("Report: https://docs.google.com/x", 11000))
        # Nov 22: a Greenhouse requisition id (5303558007) was read as the item count
        self.assertEqual(pa.staged_count("Tickets staged: 0. 6 new roles https://job-boards.greenhouse.io/x/jobs/5303558007 "
                                         "staged 5303558007 tickets", 10600), 6)


class ZeroYieldBackoff(Base):
    def test_backoff_after_consecutive_zero_hunts(self):
        for i, age in enumerate((90, 60, 30)):
            hunt(self.home, 100 + i, "product", "New items: 0. Tickets staged: 0.", age)
        bo = pa.hunt_backoff(self.queue, "product", self.home, time.time())
        self.assertEqual(bo["zeros"], 3)
        self.assertEqual(bo["wait_sec"], 40 * 60)
        self.assertGreater(bo["remaining_sec"], 0)
        events = []
        staged = pa.stage_discovery(self.queue, "product", ["T-1"], lambda *a: events.append(a), dry_run=True,
                                    home=self.home)
        self.assertEqual(staged, [])
        self.assertTrue(any(e[1] == "pipeline-ahead-backoff" for e in events), events)

    def test_yield_resets_backoff_and_cap_and_no_permanent_blacklist(self):
        hunt(self.home, 100, "jobs", "New items: 0. Tickets staged: 0.", 90)
        hunt(self.home, 101, "jobs", "New items: 0. Tickets staged: 0.", 60)
        hunt(self.home, 102, "jobs", "New items: 3. Tickets staged: 0.", 30)
        self.assertEqual(pa.hunt_backoff(self.queue, "jobs", self.home, time.time())["remaining_sec"], 0)
        self.assertEqual(pa.zero_backoff_sec(1), 0)
        self.assertLessEqual(pa.zero_backoff_sec(50), pa.ZERO_BACKOFF_MAX_SEC)
        # zeros older than 24 h do not count
        for i in range(6):
            hunt(self.home, 200 + i, "revenue", "New items: 0. Tickets staged: 0.", 26 * 60 + i)
        self.assertEqual(pa.hunt_backoff(self.queue, "revenue", self.home, time.time())["zeros"], 0)

    def test_rotates_angle_after_zero_and_keeps_angle_that_yields(self):
        now = time.time()
        hunt(self.home, 100, "jobs", "New items: 0. Tickets staged: 0.", 30, angle="ats-vertical")
        res = pa.hunt_results(self.queue, "jobs", self.home)
        self.assertNotEqual(pa.choose_angle("jobs", res, now)[0], "ats-vertical")
        hunt(self.home, 101, "jobs", "New items: 4. Tickets staged: 0.", 10, angle="salary-boards")
        res = pa.hunt_results(self.queue, "jobs", self.home)
        self.assertEqual(pa.choose_angle("jobs", res, now)[0], "salary-boards")
        cats = {a[1] for angles in pa.HUNT_ANGLES.values() for a in angles}
        self.assertTrue({"employment", "consulting", "products", "distribution", "partnerships"} <= cats)

    def test_spec_carries_strategy_and_angle(self):
        spec_angle = pa.HUNT_ANGLES["revenue"][2]
        try:
            spec = pa._discovery_spec("revenue", ["T-1"], angle=spec_angle, avoid=["buyer posts"])
        except ImportError:
            self.skipTest("overnight_topup not importable")
        self.assertIn("pipeline-ahead-revenue-public-rfp-", spec["slug"])
        blob = str(spec)
        self.assertIn("DS-HUNT-REVENUE-PUBLIC-RFP", blob)
        self.assertIn("Company-05", blob)
        self.assertIn("Company-06", blob)

    def test_hunt_runs_recorded_as_strategies_once(self):
        hunt(self.home, 100, "distribution", "New items: 0. Tickets staged: 0.", 30, angle="directories")
        hunt(self.home, 101, "distribution", "New items: 2. Tickets staged: 0.", 20, angle="newsletters")
        self.assertEqual(pa.record_hunt_yield(self.queue, self.home, "distribution"), 2)
        self.assertEqual(pa.record_hunt_yield(self.queue, self.home, "distribution"), 0)
        rows = ds.read_yield(self.queue)
        ids = {r["strategy"]: r["qualified"] for r in rows}
        self.assertEqual(ids.get("DS-HUNT-DISTRIBUTION-DIRECTORIES"), 0)
        self.assertEqual(ids.get("DS-HUNT-DISTRIBUTION-NEWSLETTERS"), 2)
        self.assertIn("DS-HUNT-DISTRIBUTION-DIRECTORIES", ds.META)
        self.assertIn("DS-EXP-HIMALAYAS", ds.META)


class SourceRest(Base):
    def test_rest_is_exponential_and_lifts_on_new_inputs(self):
        now = time.time()
        h = {"consecutive_empty": 3, "last_run_epoch": now - 50 * 60}
        self.assertEqual(de.rest_sec(h), 45 * 60)
        self.assertFalse(de.resting(h, now))
        h["consecutive_empty"] = 5
        self.assertTrue(de.resting(h, now))
        self.assertFalse(de.resting(h, now, inputs_changed=True))
        self.assertLessEqual(de.rest_sec({"consecutive_empty": 40}), de.REST_SEC)
        hunt(self.home, 300, "jobs", "New items: 1.", 1)
        self.assertGreater(de.input_epoch("hunt-evidence", self.queue, self.home), now - 3600)


class JobFilters(Base):
    def role(self, **kw):
        c = de.cand("himalayas", "role", kw.get("title", "Acme: Senior iOS Engineer"), kw.get("url", "https://x.test/1"),
                    kw.get("detail", "location United States"), kw.get("company", "Acme"), "jobs")
        c.update({k: v for k, v in kw.items() if k in ("salary_max", "body")})
        return c

    def test_salary_degree_video_and_exclusions(self):
        self.assertEqual(de.role_filter_reason(self.role(salary_max=160000)), "listed pay below $170K")
        self.assertEqual(de.role_filter_reason(self.role(salary_max=175000)), "")
        self.assertEqual(de.role_filter_reason(self.role()), "")  # no pay shown: keep
        self.assertEqual(de.role_filter_reason(self.role(body="Pay $150K - $165K base")), "listed pay below $170K")
        self.assertEqual(de.role_filter_reason(self.role(body="Salary $180,000 - $210,000")), "")
        self.assertEqual(de.role_filter_reason(self.role(body="A bachelor's degree in CS is required.")), "degree required")
        self.assertEqual(de.role_filter_reason(self.role(body="Bachelor's degree required or equivalent experience.")), "")
        self.assertEqual(de.role_filter_reason(self.role(body="Please record a short video introducing yourself.")),
                         "intro video required")
        for name in ("Company-05", "Company-06", "Company-01"):
            self.assertTrue(de.excluded(f"{name}: Senior Engineer"), name)

    def test_hourly_sweep_runs_resting_job_sources_and_counts_rejections(self):
        def fake():
            return [self.role(url="https://x.test/a", salary_max=200000),
                    self.role(url="https://x.test/b", salary_max=120000),
                    self.role(url="https://x.test/c", title="Company-06: Senior iOS Engineer", company="Company-06")]
        de.save_health(self.queue, {"fake-board": {"stream": "jobs", "consecutive_empty": 9,
                                                   "last_run_epoch": time.time() - 60}})
        res = de.jobs_sweep(self.queue, home=self.home, dry_run=True, sources={"fake-board": ("jobs", lambda q: fake())})
        self.assertEqual(res["fresh"], 1)
        why = res["health"]["fake-board"]["rejections"]
        self.assertEqual(why.get("listed pay below $170K"), 1)
        self.assertEqual(why.get("excluded company"), 1)
        de.record_source_yield(self.queue, list(de.LAST_YIELD_ROWS))
        rows = [r for r in ds.read_yield(self.queue) if r["strategy"] == "DS-EXP-FAKE-BOARD"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["qualified"], 1)


class LaneSupply(Base):
    def test_per_lane_counts_only_runnable_work(self):
        ready = self.queue / "ready"
        make_task(ready, "T-1", "apply-dots-batch-1122")
        make_task(ready, "T-2", "screen-apply-acme-senior-ios", lane="screen")
        make_task(ready, "T-3", "safedose-open-pr-fix-ci")
        make_task(ready, "T-4", "draft-a-follow-up-recruiter")
        make_task(ready, "T-5", "expand-roles-himalayas-acme")
        make_task(ready, "T-6", "research-held", hold=True)
        make_task(ready, "T-7", "research-done", result="STATUS: SUCCESS\n")
        make_task(ready, "T-8", "not-approved", approved=False)
        lanes = lane_supply.measure(self.queue)["lanes"]
        self.assertEqual({k: v["eligible"] for k, v in lanes.items()},
                         {"apply": 1, "screen": 1, "code": 1, "outreach": 1, "research": 1})


class ApplyConsistency(Base):
    """Nov 23 2026 (t1166u): discovery dropped every role at a company with one prior application,
    apply_stager allows 2; job-feed pages are bot-blocked, so feeds never reached apply_stager."""

    def test_company_rule_matches_apply_cap(self):
        de.COMPANY_COUNTS.clear()
        de.COMPANY_COUNTS.update({"acme": 1, "fullco": 2})
        one = de.cand("jobicy", "role", "Acme: Senior iOS Engineer", "https://x.test/acme", "US", "Acme", "jobs")
        two = de.cand("jobicy", "role", "Fullco: Senior iOS Engineer", "https://x.test/full", "US", "Fullco", "jobs")
        out, why = de.dedupe_reasons([one, two], set(), "acme,applied\nfullco,applied\n")
        self.assertEqual([c["company"] for c in out], ["Acme"])
        self.assertEqual(why.get("company at 2-application cap"), 1)
        de.COMPANY_COUNTS.clear()

    def test_ats_probe_finds_board_and_applies_filters(self):
        import datetime as _dt
        fresh = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=3)).isoformat()
        old = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=60)).isoformat()
        jobs = {"jobs": [
            {"title": "Senior Software Engineer, Payments", "location": {"name": "Remote - US"},
             "absolute_url": "https://job-boards.greenhouse.io/zzqxtest/jobs/6", "content": "Base pay $180,000 - $220,000",
             "first_published": old, "updated_at": old},
            {"title": "Senior Software Engineer, Mobile", "location": {"name": "Remote - US"},
             "absolute_url": "https://job-boards.greenhouse.io/zzqxtest/jobs/1", "content": "Base pay $180,000 - $220,000",
             "first_published": old, "updated_at": fresh},
            {"title": "Senior Software Engineer, Web", "location": {"name": "Remote - US"},
             "absolute_url": "https://job-boards.greenhouse.io/zzqxtest/jobs/2", "content": "Base pay $120,000 - $150,000"},
            {"title": "Software Engineer II", "location": {"name": "Remote - US"},
             "absolute_url": "https://job-boards.greenhouse.io/zzqxtest/jobs/3", "content": ""},
            {"title": "Staff Engineer, Platform", "location": {"name": "Hybrid - Austin"},
             "absolute_url": "https://job-boards.greenhouse.io/zzqxtest/jobs/4", "content": ""},
            {"title": "Senior Full Stack Engineer", "location": {"name": "Remote - US"},
             "absolute_url": "https://job-boards.greenhouse.io/zzqxtest/jobs/5",
             "content": "Please record a short video introducing yourself"},
        ]}
        calls = []

        def get(url):
            calls.append(url)
            if "boards-api.greenhouse.io/v1/boards/zzqxtest/" in url:
                return jobs
            raise OSError("404")
        runner = Path(self.root) / "submit-greenhouse.mjs"
        runner.write_text("reasons.push('Live Greenhouse posting outside the headless freshness window')")
        saved = de.GH_RUNNER
        de.GH_RUNNER = runner
        try:
            res = de.ats_probe(self.queue, self.home, ["Zzqx Test Inc", "Company-06", "Company-12"], get=get, dry_run=True,
                               workers=2)
            runner.write_text("// rule removed")  # runner no longer routes old postings to screen: neither does discovery
            res2 = de.ats_probe(self.queue, self.home, ["Zzqx Test Inc"], get=get, dry_run=True, workers=2)
        finally:
            de.GH_RUNNER = saved
        self.assertEqual(res2["rejections"].get("greenhouse posting outside runner freshness window"), None)
        self.assertEqual(res2["fit"], 2)
        self.assertEqual(res["boards"], 1)
        self.assertEqual(res["postings"], 6)
        # submit-greenhouse.mjs routes postings older than 14d and not updated in 30d to screen; never batch them.
        self.assertEqual(res["rejections"].get("greenhouse posting outside runner freshness window"), 1)
        self.assertEqual(res["fit"], 1)
        self.assertEqual(res["rejections"].get("listed pay below $170K"), 1)
        self.assertEqual(res["rejections"].get("below senior"), 1)
        self.assertEqual(res["rejections"].get("not remote"), 1)
        self.assertEqual(res["rejections"].get("intro video required"), 1)
        self.assertFalse(any("company-06" in u or "company-12" in u for u in calls), calls)
        self.assertIn("DS-EXP-ATS-PROBE", ds.META)


if __name__ == "__main__":
    run()
