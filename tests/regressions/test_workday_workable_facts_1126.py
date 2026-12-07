#!/usr/bin/env python3
"""Workday and Workable public posting facts are attached before the pre-handoff filter."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import apply_prefilter as pf
import build_batch as bb

CHG_URL = "https://chghealthcare.wd1.myworkdayjobs.com/External/job/Salt-Lake-City-UT/Senior-Staff-Software-Engineer_JR104675"
LUMERIS_URL = "https://lumeris.wd1.myworkdayjobs.com/LC/job/Virtual--Microsoft-Teams/Sr-Mobile-Software-Engineer_R0007082"
LUMERIS_PRINCIPAL_URL = "https://lumeris.wd1.myworkdayjobs.com/LC/job/Virtual--Microsoft-Teams/Principal-Mobile-Software-Engineer_R0007066"
NEOREACH_URL = "https://jobs.workable.com/view/evfhLNc8oCzm9W6gu6Bkso/remote-senior-data-%26-ai-engineer-in-united-states-at-neoreach"
LEVER_URL = "https://jobs.lever.co/iheartjane/f8b240e5-ccdb-4e65-a4ce-1179e15ce35c"

CHG_JSON = json.dumps({
    "jobPostingInfo": {
        "title": "Senior Staff Software Engineer",
        "jobDescription": "<p>Bachelor's degree required in Computer Science or a related field.</p>",
        "location": "United States (Remote)",
        "remoteType": "Remote",
        "country": {"descriptor": "United States"},
    }
})
LUMERIS_JSON = json.dumps({
    "jobPostingInfo": {
        "title": "Sr. Mobile Software Engineer",
        "jobDescription": "<p>US remote. The listed range tops out at $166,114.75.</p>",
        "location": "Virtual, Microsoft Teams",
        "remoteType": "Remote",
        "baseSalary": {"currency": "USD", "value": {"minValue": 150000, "maxValue": 166114.75}},
    }
})
LUMERIS_PHONE_HTML = """
<html><body>
<script type="application/ld+json">
{"@type":"JobPosting","title":"Principal Mobile Software Engineer",
 "description":"A US remote mobile engineering role.",
 "jobLocationType":"TELECOMMUTE",
 "jobLocation":{"address":{"addressCountry":"US","addressLocality":"United States"}}}
</script>
<form>
<label for="phone">Phone number (required)</label>
<input id="phone" type="tel" name="phone" required aria-label="Phone number">
</form>
</body></html>
"""
NEOREACH_HTML = """
<html><body>
<script type="application/ld+json">
{"@type":"JobPosting","title":"Senior Data & AI Engineer",
 "description":"Location: Remote (U.S.) Employment Type: Part-Time Contract. Preferred Experience: GitHub profile, portfolio, or technical case study, if available. Application Materials: Two relevant projects outlining your contribution and measurable results. GitHub profile, portfolio, or technical case study, if available. Earliest start date, weekly availability, and preferred hourly rate. Success Criteria: 30 days: Complete a focused data assessment.",
 "jobLocationType":"TELECOMMUTE",
 "jobLocation":{"address":{"addressCountry":"United States"}}}
</script>
</body></html>
"""
PORTFOLIO_ONLY_HTML = """
<html><body>
<script type="application/ld+json">
{"@type":"JobPosting","title":"Senior Software Engineer",
 "description":"US remote. Application Materials: GitHub profile, portfolio, or technical case study, if available. Success Criteria: Ship in 30 days. Compensation is unpriced and competitive.",
 "jobLocationType":"TELECOMMUTE",
 "jobLocation":{"address":{"addressCountry":"United States"}}}
</script>
</body></html>
"""
KEEP_JSON = json.dumps({
    "jobPostingInfo": {
        "title": "Senior Software Engineer",
        "jobDescription": "<p>No degree required. US remote. Compensation is competitive and unpriced.</p>",
        "location": "Remote, United States",
        "remoteType": "Remote",
    }
})

CTX = {"queue": None, "applied_counts": {}, "rules": {"interview_hold": [], "always_block_orgs": []}, "cap": 2}


class PublicFacts(unittest.TestCase):
    def test_workday_cxs_url(self):
        got = pf.workday_cxs_url(LUMERIS_URL)
        self.assertEqual(
            got,
            "https://lumeris.wd1.myworkdayjobs.com/wday/cxs/lumeris/LC/job/Virtual--Microsoft-Teams/Sr-Mobile-Software-Engineer_R0007082",
        )
        self.assertEqual(pf.workday_cxs_url(NEOREACH_URL), "")

    def test_html_supplied_never_fetches(self):
        def boom(url, timeout=12):
            raise AssertionError(f"fetch should not run, got {url}")
        facts = pf.facts_from_public_posting(CHG_URL, html=CHG_JSON, fetch=boom)
        self.assertIn("degree", facts.get("description", "").lower())

    def test_chg_degree_is_dropped_after_facts(self):
        facts = pf.enrich_facts(
            {"company": "CHG Healthcare", "role": "Senior Staff Software Engineer", "url": CHG_URL},
            html=CHG_JSON,
            fetch=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no fetch")),
        )
        drop, reason = pf.assess(facts, CTX)
        self.assertTrue(drop, reason)
        self.assertIn("degree", reason.lower())

    def test_lumeris_pay_is_dropped_after_facts(self):
        facts = pf.enrich_facts(
            {"company": "Lumeris", "role": "Sr. Mobile Software Engineer", "url": LUMERIS_URL},
            html=LUMERIS_JSON,
        )
        self.assertTrue(facts.get("compensation") or (facts.get("salaryRange") or {}).get("max"))
        drop, reason = pf.assess(facts, CTX)
        self.assertTrue(drop, reason)
        self.assertIn("170k", reason.lower().replace(" ", "").replace(",", ""))

    def test_lumeris_phone_field_is_dropped_after_facts(self):
        facts = pf.enrich_facts(
            {"company": "Lumeris", "role": "Principal Mobile Software Engineer", "url": LUMERIS_PRINCIPAL_URL},
            html=LUMERIS_PHONE_HTML,
        )
        drop, reason = pf.assess(facts, CTX)
        self.assertTrue(drop, reason)
        self.assertIn("phone", reason.lower())

    def test_neoreach_workable_unverified_is_dropped_after_facts(self):
        facts = pf.enrich_facts(
            {"company": "NeoReach", "role": "Senior Data & AI Engineer", "url": NEOREACH_URL},
            html=NEOREACH_HTML,
        )
        drop, reason = pf.assess(facts, CTX)
        self.assertTrue(drop, reason)
        self.assertIn("unverified", reason.lower())

    def test_unpriced_us_remote_workday_survives(self):
        facts = pf.enrich_facts(
            {"company": "Acme", "role": "Senior Software Engineer", "url": CHG_URL},
            html=KEEP_JSON,
        )
        drop, reason = pf.assess(facts, CTX)
        self.assertFalse(drop, reason)

    def test_lever_url_is_left_alone(self):
        role = {"company": "Jane Technologies", "role": "Senior Software Engineer, Ads",
                "url": LEVER_URL, "location": "Remote, United States", "workplace": "remote"}
        calls = []
        def fetch(url, timeout=12):
            calls.append(url)
            return "{}"
        out = pf.enrich_facts(role, fetch=fetch)
        self.assertEqual(calls, [])
        self.assertEqual(out, role)

    def test_instinct_facts_feeds_handoff_ok(self):
        skipped = []
        facts = bb.instinct_facts(
            {"company": "Lumeris", "role": "Sr. Mobile Software Engineer", "url": LUMERIS_URL},
            html=LUMERIS_JSON,
        )
        self.assertFalse(bb.handoff_ok(facts, skipped, CTX))
        self.assertEqual(len(skipped), 1)
        self.assertIn("170", skipped[0]["reason"].replace(",", ""))


    def test_optional_portfolio_in_application_materials_survives(self):
        facts = pf.enrich_facts(
            {"company": "Acme", "role": "Senior Software Engineer", "url": NEOREACH_URL},
            html=PORTFOLIO_ONLY_HTML,
        )
        drop, reason = pf.assess(facts, CTX)
        self.assertFalse(drop, reason)

    def test_today_slipthroughs_all_drop_once_facts_are_attached(self):
        rows = [
            ("CHG Healthcare", "Senior Staff Software Engineer", CHG_URL, CHG_JSON),
            ("Lumeris", "Sr. Mobile Software Engineer", LUMERIS_URL, LUMERIS_JSON),
            ("Lumeris", "Principal Mobile Software Engineer", LUMERIS_PRINCIPAL_URL, LUMERIS_PHONE_HTML),
            ("NeoReach", "Senior Data & AI Engineer", NEOREACH_URL, NEOREACH_HTML),
        ]
        kept = []
        for company, role, url, html in rows:
            facts = pf.enrich_facts({"company": company, "role": role, "url": url}, html=html)
            drop, reason = pf.assess(facts, CTX)
            if not drop:
                kept.append((company, role, reason))
        self.assertEqual(kept, [])


if __name__ == "__main__":
    unittest.main()
