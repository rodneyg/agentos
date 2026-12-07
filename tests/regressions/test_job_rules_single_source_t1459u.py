"""Incident t1459u (Nov 26 2026, 4:04 PM ET): the 1:10 PM apply-pool audit (apply-reconcile-279-1126)
dropped 30 roles as "posted more than 30 days ago". Rodney's established campaign rule allows postings
up to three months old. Root cause: apply_guard defaulted to 30 days and treated three months as an
opt-in "--campaign hiringcafe" flag; build_batch hard-coded 30 days; two econ_supply scouts and the
jobs-daily brief said 14 days; build_batch's active-interview list missed Company-09 Studios and Company-10;
the degree prefilter dropped roles that only *preferred* a degree.

Two-sided: the shared window (three calendar months, from config/policy_rules.json job_campaign)
must allow a 91-day posting and still block a 93-day one, and every filter must read the same source.
"""
import datetime as dt
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from _rt import AQ, TOOLS  # noqa: F401  (puts tools/ on sys.path)

import apply_guard as ag
import apply_prefilter as pf
import apply_stager as stager
import job_rules

NOV26 = dt.date(2026, 11, 26)
NOW = dt.datetime(2026, 11, 26, 16, 4, tzinfo=job_rules.ET)


class SharedRulesSource(unittest.TestCase):
    def test_policy_rules_json_holds_the_campaign_rules(self):
        data = json.loads((AQ / "config" / "policy_rules.json").read_text(encoding="utf-8"))
        jc = data["job_campaign"]
        self.assertEqual(jc["max_posting_age_months"], 3)
        self.assertEqual(jc["salary_floor_usd"], 170000)
        self.assertEqual(jc["desired_salary_answer_usd"], 200000)
        self.assertEqual(jc["company_cap"], 2)
        for k in ("max_posting_age_months", "salary_floor_usd", "company_cap"):
            self.assertEqual(job_rules.DEFAULTS[k], jc[k], f"job_rules fallback drifted from JSON: {k}")

    def test_three_month_window_is_about_ninety_days(self):
        self.assertEqual(job_rules.posting_cutoff(NOV26), dt.date(2026, 8, 26))
        self.assertEqual(job_rules.max_posting_age_days(NOV26), 92)
        for day in (dt.date(2026, 3, 31), dt.date(2026, 5, 31), dt.date(2026, 12, 31), dt.date(2027, 2, 28)):
            self.assertTrue(89 <= job_rules.max_posting_age_days(day) <= 92, day)
            self.assertGreaterEqual(job_rules.max_posting_age_days(day), 89)

    def test_every_filter_reads_the_same_numbers(self):
        import build_batch as bb
        self.assertEqual(ag.resolve_max_age_days(today=NOV26), job_rules.max_posting_age_days(NOV26))
        self.assertEqual(ag.resolve_max_age_days(campaign="hiringcafe", today=NOV26), 92)
        self.assertEqual(bb.MAX_AGE_DAYS, job_rules.max_posting_age_days())
        self.assertEqual(pf.SALARY_FLOOR, job_rules.salary_floor())
        self.assertEqual(bb.SALARY_FLOOR, job_rules.salary_floor())
        self.assertEqual(ag.CAP, job_rules.company_cap())
        self.assertEqual(pf.CAP, job_rules.company_cap())

    def test_changing_the_json_changes_the_guard(self):
        data = json.loads((AQ / "config" / "policy_rules.json").read_text(encoding="utf-8"))
        data["job_campaign"]["max_posting_age_months"] = 6
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "rules.json"
            p.write_text(json.dumps(data), encoding="utf-8")
            old = os.environ.get("AQ_POLICY_RULES")
            os.environ["AQ_POLICY_RULES"] = str(p)
            try:
                self.assertEqual(job_rules.posting_cutoff(NOV26), dt.date(2026, 5, 26))
                self.assertEqual(ag.resolve_max_age_days(today=NOV26), (NOV26 - dt.date(2026, 5, 26)).days)
            finally:
                if old is None:
                    os.environ.pop("AQ_POLICY_RULES", None)
                else:
                    os.environ["AQ_POLICY_RULES"] = old


class WindowTwoSided(unittest.TestCase):
    def gate(self, iso):
        return ag.posting_age_gate('{"job":{"publishedDate":"%sT12:00:00-04:00"}}' % iso, now=NOW)

    def test_guard_default_allows_inside_three_months(self):
        for iso, age in (("2026-10-12", 45), ("2026-09-01", 86), ("2026-08-27", 91), ("2026-08-26", 92)):
            out = self.gate(iso)
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["age_days"], age)

    def test_guard_default_blocks_outside_three_months(self):
        out = self.gate("2026-08-25")
        self.assertFalse(out["ok"], out)
        self.assertIn("93 days old (limit 92)", out["reason"])

    def test_unknown_date_still_blocked(self):
        out = ag.posting_age_gate("<html>Posted recently</html>", now=NOW)
        self.assertFalse(out["ok"], out)

    def test_stager_uses_same_window(self):
        self.assertEqual(stager.posting_age_skip_reason({"posted": "2026-09-01"}, NOV26), "")
        self.assertIn("limit 92", stager.posting_age_skip_reason({"posted": "2026-08-01"}, NOV26))


class NoHardCodedNarrowing(unittest.TestCase):
    STALE = [
        re.compile(r"^\s*MAX_POSTING_AGE_DAYS\s*=\s*\d+", re.M),
        re.compile(r"\bage\s*>\s*(14|30)\b"),
        re.compile(r"/ 86400 > (14|30)\b"),
        re.compile(r"posted (in the last|<=) 14 days"),
        re.compile(r"older than 30 days"),
        re.compile(r"default 30 days"),
        re.compile(r"posted or updated in the last 14 days"),
    ]

    def test_no_stale_window_in_filters_or_briefs(self):
        files = [TOOLS / n for n in ("apply_guard.py", "apply_stager.py", "apply_prefilter.py", "build_batch.py", "econ_supply.py")]
        files += [AQ / "TASK_RULES.md", AQ / "templates" / "apply-task-rules.md", AQ / "templates" / "jobs-daily-TASK.tmpl"]
        files += [AQ / "playbooks" / f for f in ("ashby-apply.md", "greenhouse-apply.md", "jazzhr-breezy-apply.md",
                                                  "workday-apply.md")]
        for f in files:
            text = f.read_text(encoding="utf-8")
            for rx in self.STALE:
                self.assertIsNone(rx.search(text), f"{f.name}: {rx.pattern}")
        # job-sourcing.md keeps dated run logs; only its rule line is checked.
        js = (AQ / "playbooks" / "job-sourcing.md").read_text(encoding="utf-8").splitlines()[:12]
        self.assertFalse(any("older than 30 days" in line for line in js))

    def test_econ_scout_briefs_use_shared_window(self):
        import econ_supply
        blob = json.dumps([list(x) for x in econ_supply.T1224_SCOUTS])
        self.assertIn("posted in the last 3 months", blob)
        self.assertIn("posted within the last 3 months", blob)


class InterviewHoldsAndDegree(unittest.TestCase):
    def test_build_batch_active_list_covers_policy_holds(self):
        import build_batch as bb
        import policy
        for name in policy.interview_hold_companies():
            self.assertIn(name.casefold(), bb.ACTIVE)

    def test_degree_preferred_is_not_a_requirement(self):
        self.assertFalse(pf.degree_required("Bachelor's degree in Computer Science preferred."))
        self.assertFalse(pf.degree_required("A master's degree is a plus."))
        self.assertFalse(pf.degree_required("Requirements: 6+ years of React.\nPreferred Qualifications:\n- Bachelor's degree in CS"))
        self.assertFalse(pf.degree_required("Bachelor's degree or equivalent practical experience."))

    def test_degree_required_still_drops(self):
        self.assertTrue(pf.degree_required("Bachelor's degree in Computer Science required."))
        self.assertTrue(pf.degree_required("Minimum Qualifications:\n- Bachelor's degree in Computer Science\n- 5 years of Swift"))
        drop, why = pf.assess({"company": "Acme", "role": "Senior Software Engineer", "location": "Remote - US",
                               "description": "Bachelor's degree required in Computer Science."}, {"applied_counts": {}})
        self.assertTrue(drop)
        self.assertEqual(why, "degree required")


class RequiredPhoneOnPublicForm(unittest.TestCase):
    """Two-sided: filevine/agiloft/sysdig Lever forms mark phone `required` and must be skipped;
    MoonPay's Lever form has an optional phone and a required city location, which is allowed."""
    LEVER_REQ = ('<form><input type="text" name="name" required><input type="email" name="email" required>'
                 '<input type="text" data-qa="phone-input" name="phone" required>'
                 '<input class="location-input" type="text" name="location" required></form>')
    LEVER_OPT = ('<form><input type="text" name="name" required><input type="email" name="email" required>'
                 '<input type="text" data-qa="phone-input" name="phone">'
                 '<input class="location-input" type="text" name="location" required></form>')

    def test_required_phone_blocks(self):
        import apply_form_gate as afg
        why = afg.form_policy_reason("https://jobs.lever.co/filevine/x/apply", html=self.LEVER_REQ)
        self.assertTrue(why.startswith(afg.PII_REQUIRED), why)
        self.assertIn("phone", why)

    def test_optional_phone_and_city_location_pass(self):
        import apply_form_gate as afg
        self.assertEqual(afg.form_policy_reason("https://jobs.lever.co/moonpay/x/apply", html=self.LEVER_OPT), "")
        self.assertEqual(afg.required_pii_fields('<input name="email_address" required>'), [])

    def test_ashby_429_is_retried_not_unverified(self):
        import build_batch as bb
        import urllib.error
        calls = {"n": 0}
        payload = {"data": {"jobPosting": {"id": "abc", "applicationForm": {"sections": [{"fieldEntries": [
            {"field": {"title": "Name"}, "isRequired": True}]}]}}}}

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, *a): return json.dumps(payload).encode()

        def fake(req, timeout=8):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", hdrs=None, fp=None)
            return Resp()
        from unittest.mock import patch
        with patch.object(bb.urllib.request, "urlopen", side_effect=fake), patch.object(bb, "ASHBY_429_BACKOFF_SEC", 0):
            fields = bb.fetch_ashby_form("acme", "abc")
        self.assertIsNotNone(fields)
        self.assertEqual(calls["n"], 2)


if __name__ == "__main__":
    unittest.main()
