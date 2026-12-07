"""Incident: Nov 23 2026 (t1166u follow-up).
1. Company-07 became an active-interview company (intro chat Mon Nov 30) but was in none of the ~17
   hard-coded exclusion lists or playbooks/apply-exclusions.txt, so discovery, apply batches and
   outreach could all have targeted it.
2. ats-probe queued Wemolo "Senior Applied AI Engineer (all genders)" to the Dots lane: apply_stager's
   NONUS only checked the location, and EU title markers ((all genders), m/w/d) were never checked.
Fix: Company-07 in the central exclusions file and every list; NONUS_MARK on title + location in
apply_stager.eligible and discover_expand.role_filter_reason.
"""
import datetime as dt
from pathlib import Path
from _rt import Base, run
import apply_guard as ag
import apply_stager as a
import discover_expand as de

TOOLS = Path(a.__file__).resolve().parent
LISTS = ["apply_stager.py", "build_batch.py", "discover.py", "discover_expand.py", "handoff_runner.py",
         "headless_guard.py", "opportunity_engine.py", "outreach_sender.py", "outreach_stager.py",
         "overnight_backlogs.py", "overnight_topup.py", "unattended_test_eval.py", "needs_rodney_guard.py",
         "stage_linkedin_instinct_replies.py", "pipeline_ahead.py", "relationship_guard.py", "econ_refresh.py"]


def role(company, title, location="Remote - US", n=1):
    return {"company": company, "title": title, "location": location,
            "url": f"https://job-boards.greenhouse.io/x/jobs/{n}", "source": "t", "source_task": "T-x"}


class ActiveInterviewCompany_07(Base):
    def test_central_exclusions_file(self):
        ex = ag.active_exclusions(ag.EXCLUSIONS, dt.date.today())
        self.assertTrue(any(k in ex for k in ag.company_keys("Company-07")))
        self.assertTrue(any(k in ex for k in ag.company_keys("Company-05")))

    def test_every_hardcoded_list(self):
        for f in LISTS:
            self.assertIn("company-07", (TOOLS / f).read_text(encoding="utf-8").lower(), f)

    def test_discovery_and_apply_drop_company_07(self):
        self.assertTrue(de.excluded("Company-07: Senior Software Engineer"))
        out = a.eligible([role("Company-07", "Senior Software Engineer, Autonomy")], self.queue, self.home, dt.date.today())
        self.assertEqual(out, [])


class NonUSMarkers(Base):
    def test_apply_stager(self):
        bad = [role("Wemolo", "Senior Applied AI Engineer (all genders)", "Remote", 1),
               role("Acme GmbH", "Senior Software Engineer (m/w/d)", "Remote", 2),
               role("Beta", "Senior Backend Engineer", "Remote - EU only", 3),
               role("Gamma", "Staff Platform Engineer (f/m/x)", "Remote", 4)]
        good = role("Zzqx Test", "Senior Software Engineer, Backend", "Remote - US", 5)
        out = a.eligible(bad + [good], self.queue, self.home, dt.date.today())
        self.assertEqual([r["company"] for r in out], ["Zzqx Test"])

    def test_discover_expand_filter(self):
        c = {"kind": "role", "title": "Senior Applied AI Engineer (all genders)", "detail": "Remote", "body": ""}
        self.assertEqual(de.role_filter_reason(c), "non-US marker")
        c = {"kind": "role", "title": "Senior Applied AI Engineer", "detail": "Remote - US",
             "body": "We serve customers in Europe and the US. Salary $190,000 - $230,000"}
        self.assertEqual(de.role_filter_reason(c), "")


class ProbeUSOnly(Base):
    """Nov 23 19:54: the remote-company probe staged Sao Paulo, Buenos Aires, Italy, Budapest and EU-board roles."""

    def test_us_location_rule(self):
        no = [("Sao Paulo Remote", "", "https://jobs.lever.co/x/1"), ("São Paulo Remote", "", ""),
              ("Flexible - Italy Remote", "", ""), ("Budapest, Hungary Remote", "", ""), ("Mapbox Japan Remote", "", ""),
              ("Remote (UTC-3 to UTC+3) Remote", "", ""), ("Santo Domingo Remote", "United States clients", ""), ("Ciudad de México Remote", "United States", ""),
              ("Remote", "Join our nearshore team serving United States clients", ""), ("Remote", "Work from anywhere", ""),
              ("Remote", "United States", "https://job-boards.eu.greenhouse.io/stabilityai/jobs/1")]
        yes = [("Remote, based in the US", "", ""), ("Seattle Remote", "", ""), ("San Mateo, CA Remote", "", ""),
               ("Remote - United States", "", ""), ("Remote", "Open to candidates in the United States.", "")]
        for loc, text, url in no:
            self.assertFalse(de.us_location_ok(loc, text, url), loc)
        for loc, text, url in yes:
            self.assertTrue(de.us_location_ok(loc, text, url), loc)


class PartialBatchWhenIdle(Base):
    """Nov 23 20:16: headless idle, 3 eligible roles, no batch until 90 min after the last one."""

    def test_idle_lane_gets_partial_batch(self):
        import time
        st = {"last_epoch": time.time() - 60}
        now = dt.datetime.now()
        self.assertEqual(a.batch_size_for(st, now, 3), a.BATCH)
        self.assertEqual(a.batch_size_for(st, now, 3, lane_idle=True), 3)
        self.assertTrue(a.headless_apply_idle(self.queue, self.home))
        (Path(self.queue) / "next-queue" / "T-1-apply-auto-acme").mkdir(parents=True)
        self.assertFalse(a.headless_apply_idle(self.queue, self.home))


class LatinAmerica(Base):
    def test_remote_latin_america(self):
        import discover_expand as de
        self.assertFalse(de.us_location_ok("Remote Latin America", "", "https://www.twindo.com/careers/?gh_jid=1"))


class LeverToDots(Base):
    def test_lever_not_headless(self):
        self.assertFalse(a.headless_submittable({"url": "https://jobs.lever.co/sysdig/af80"}))
        self.assertFalse(a.headless_submittable({"url": "https://jobs.ashbyhq.com/x/1"}))
        self.assertTrue(a.headless_submittable({"url": "https://job-boards.greenhouse.io/x/jobs/1"}))

    def test_lever_goes_to_instinct(self):
        role = {"company": "Acme", "title": "Staff Engineer", "url": "https://jobs.lever.co/acme/1"}
        self.assertEqual(a.route_to_instinct(self.queue, [role]), 1)
        self.assertEqual(a.route_to_instinct(self.queue, [role]), 0)
        text = (Path(self.queue) / "handoffs" / "instinct-apply-backlog.tsv").read_text()
        self.assertIn("jobs.lever.co/acme/1", text)


if __name__ == "__main__":
    run()
