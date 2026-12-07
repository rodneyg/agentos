#!/usr/bin/env python3
"""Pre-handoff filter, DONE RESULT.md updates, and skip-aware reconcile (Nov 26 2026)."""
from __future__ import annotations

import csv
import datetime as dt
import json
import sys
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import apply_prefilter as pf
import build_batch as bb
import handoff_reconcile as hr
import handoff_runner as runner
from _rt import make_env

ET = ZoneInfo("America/Detroit")


def _req(title, typ=""):
    field = {"title": title}
    if typ:
        field["type"] = typ
    return {"isRequired": True, "field": field}


def _w(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# Today's 14 roles (T-21546, T-21607, T-21640, T-20831, T-21076) with the facts
# that were knowable before handoff. Every one must be dropped.
TODAY_14 = [
    {"company": "Canals", "role": "Senior Software Engineer - Brazil",
     "url": "https://jobs.ashbyhq.com/canals/8c12377c-a781-4c6a-999e-d135aa43420c/application",
     "location": "Sao Paulo or Porto Alegre", "form_fields": [_req("Phone number")],
     "batch": "T-21546"},
    {"company": "Prompt", "role": "Senior Full Stack Engineer - Data & Analytics",
     "url": "https://jobs.ashbyhq.com/Prompt/1ed8373f-f0e1-4c90-a168-98f91bc41f8f/application",
     "location": "Remote, United States", "workplace": "remote",
     "form_fields": [_req("How many professional years of experience do you have building production data systems?"),
                     _req("Which areas did you own end to end?")],
     "batch": "T-21546"},
    {"company": "Vclusterlabs", "role": "Staff Network Engineer (AI Infrastructure)",
     "url": "https://jobs.ashbyhq.com/vClusterLabs/53e83ef8-e438-45f5-ba77-4edd5d7c1d01/application",
     "location": "Remote, United States", "workplace": "remote",
     "batch": "T-21546", "cap": True},
    {"company": "Cerebras", "role": "AI Inference Core - Senior Senior Software Engineer for DevOps",
     "url": "https://jobs.ashbyhq.com/cerebras/ddc0eea7-3d35-41b5-98de-8978b1c7cdcf/application",
     "location": "Sunnyvale or Toronto", "workplace": "hybrid", "batch": "T-21546"},
    {"company": "Commure", "role": "Staff Software Engineer, Accounts & Ledgering",
     "url": "https://jobs.ashbyhq.com/Commure/90ae40c9-4a80-43da-9a41-df7a3fd99020/application",
     "location": "Mountain View, Los Angeles, or San Francisco", "workplace": "hybrid", "batch": "T-21546"},
    {"company": "careers.azx.io", "role": "Senior Backend Engineer  (AI Platform)",
     "url": "https://jobs.ashbyhq.com/careers.azx.io/c5a511e6-e605-434d-8236-d9746df75eb2/application",
     "location": "Remote, United States", "workplace": "remote",
     "form_fields": [_req("How often you worked directly with nontechnical stakeholders in your last role"),
                     _req("What personally motivates you about this role?")],
     "batch": "T-21607"},
    {"company": "hercules", "role": "Staff Software Engineer, Hercules Database (Rust)",
     "url": "https://jobs.ashbyhq.com/hercules/f13871b1-16a5-4d4f-9e4b-2a040e84071d/application",
     "location": "Remote, United States", "workplace": "remote",
     "form_fields": [_req("Links to work you are most proud of"),
                     _req("How you use AI in your work")],
     "batch": "T-21607"},
    {"company": "owner", "role": "Staff Software Engineer, Identity and Access Management",
     "url": "https://jobs.ashbyhq.com/owner/2fa4d97f-2bc3-4963-88cb-6b95a8412b23/application",
     "location": "Remote, United States", "workplace": "remote",
     "form_fields": [_req("What specifically at Owner interests you?")],
     "batch": "T-21607", "cap": True},
    {"company": "ScribdInc", "role": "Staff Backend Engineer (Payments and Billing)",
     "url": "https://jobs.ashbyhq.com/ScribdInc/469270ab-5517-400a-884d-afc85a3821b3/application",
     "location": "hybrid", "workplace": "hybrid", "form_fields": [_req("Phone number")],
     "batch": "T-21640"},
    {"company": "CHG Healthcare", "role": "Senior Staff Software Engineer",
     "url": "https://chghealthcare.wd1.myworkdayjobs.com/External/job/Salt-Lake-City-UT/Senior-Staff-Software-Engineer_JR104675",
     "location": "United States (Remote)", "workplace": "remote",
     "description": "Bachelor's degree required in Computer Science or a related field.",
     "batch": "T-20831"},
    {"company": "Lumeris", "role": "Sr. Mobile Software Engineer",
     "url": "https://lumeris.wd1.myworkdayjobs.com/LC/job/Virtual--Microsoft-Teams/Sr-Mobile-Software-Engineer_R0007082",
     "location": "Virtual - Microsoft Teams", "workplace": "remote",
     "compensation": "The listed range tops out at $166,114.75",
     "batch": "T-20831"},
    {"company": "Lumeris", "role": "Principal Mobile Software Engineer",
     "url": "https://lumeris.wd1.myworkdayjobs.com/LC/job/Virtual--Microsoft-Teams/Principal-Mobile-Software-Engineer_R0007066",
     "location": "Virtual - Microsoft Teams", "workplace": "remote",
     "form_fields": [_req("Phone", typ="phone")],
     "batch": "T-20831"},
    {"company": "Jane Technologies", "role": "Senior Software Engineer, Ads",
     "url": "https://jobs.lever.co/iheartjane/f8b240e5-ccdb-4e65-a4ce-1179e15ce35c",
     "location": "Remote, United States", "workplace": "remote",
     "form_fields": [_req("Mobile phone number")],
     "batch": "T-20831"},
    {"company": "NeoReach", "role": "Senior Data & AI Engineer",
     "url": "https://jobs.workable.com/view/evfhLNc8oCzm9W6gu6Bkso/remote-senior-data-%26-ai-engineer-in-united-states-at-neoreach",
     "location": "United States (Remote)", "workplace": "remote",
     "instructions": "Application instructions ask for weekly availability and a preferred hourly rate. Both are required.",
     "batch": "T-21076"},
]


class PayParser(unittest.TestCase):
    def test_dollar_and_k_and_unpriced(self):
        self.assertEqual(pf.listed_pay_top("tops out at $166,114.75"), 166114.75)
        self.assertTrue(pf.pay_below_floor("The range is $150,000 - $166,114.75"))
        self.assertFalse(pf.pay_below_floor("$170,000 - $200,000"))
        self.assertFalse(pf.pay_below_floor("$170k-$220k"))
        self.assertTrue(pf.pay_below_floor("$166k"))
        self.assertIsNone(pf.listed_pay_top("Competitive salary, unpriced"))
        self.assertFalse(pf.pay_below_floor("Competitive salary, unpriced"))


class Prefilter(unittest.TestCase):
    def setUp(self):
        self.ctx = {
            "queue": None,
            "applied_counts": {"vclusterlabs": 2, "owner": 2, "ownercom": 2},
            "rules": {
                "always_block_orgs": ["formerco", "partnerco"],
                "interview_hold": [
                    {"name": "Company-10", "needles": ["company-10"]},
                    {"name": "Company-01", "needles": ["company-01"]},
                ],
            },
            "cap": 2,
        }

    def test_today_14_all_filtered_before_handoff(self):
        kept, dropped = pf.filter_roles(TODAY_14, self.ctx, log=False)
        self.assertEqual(kept, [], [r.get("company") for r in kept])
        self.assertEqual(len(dropped), 14)
        by_co = {r["company"]: r["reason"] for r in dropped}
        # Each of the 14 has a recorded reason.
        for role in TODAY_14:
            self.assertIn(role["company"], by_co)
            self.assertTrue(by_co[role["company"]], role["company"])
        self.assertIn("not US remote", by_co["Canals"])
        self.assertIn("unverified", by_co["Prompt"].lower())
        self.assertIn("company cap", by_co["Vclusterlabs"])
        self.assertIn("not US remote", by_co["Cerebras"])
        self.assertIn("not US remote", by_co["Commure"])
        self.assertIn("unverified", by_co["careers.azx.io"].lower())
        self.assertIn("unverified", by_co["hercules"].lower())
        self.assertIn("company cap", by_co["owner"])
        self.assertTrue("phone" in by_co["ScribdInc"].lower() or "not US remote" in by_co["ScribdInc"])
        self.assertIn("degree", by_co["CHG Healthcare"].lower())
        # Two Lumeris roles (pay floor and phone); by_co keeps the last one, so check both records.
        lumeris = [r for r in dropped if r["company"] == "Lumeris"]
        self.assertEqual(len(lumeris), 2)
        reasons = " ".join(r["reason"] for r in lumeris).lower()
        self.assertIn("170", reasons.replace(",", ""))
        self.assertIn("phone", reasons)
        self.assertIn("phone", by_co["Jane Technologies"].lower())
        self.assertIn("unverified", by_co["NeoReach"].lower())

    def test_filter_logs_each_drop(self):
        root, home, queue = make_env()
        self.ctx["queue"] = queue
        _, dropped = pf.filter_roles(TODAY_14, self.ctx, log=True)
        log = queue / "handoffs" / "prefilter-drops.tsv"
        self.assertTrue(log.is_file())
        rows = list(csv.DictReader(log.open(), delimiter="\t"))
        self.assertEqual(len(rows), 14)
        self.assertEqual(len(dropped), 14)
        self.assertTrue(all(r.get("reason") for r in rows))

    def test_keeps_unpriced_us_remote_without_blockers(self):
        role = {"company": "Acme", "role": "Senior Software Engineer",
                "location": "Remote, United States", "workplace": "remote",
                "form_fields": [_req("Email")]}
        drop, reason = pf.assess(role, self.ctx)
        self.assertFalse(drop, reason)

    def test_held_company_from_policy_rules(self):
        drop, reason = pf.assess({"company": "Company-10", "role": "Senior Software Engineer",
                                  "location": "Remote, United States", "workplace": "remote"}, self.ctx)
        self.assertTrue(drop)
        self.assertIn("Company-10", reason)

    def test_intro_video(self):
        drop, reason = pf.assess({
            "company": "Acme", "role": "Senior Software Engineer",
            "location": "Remote, United States", "workplace": "remote",
            "description": "Please record a video of yourself as an intro video for the hiring team.",
        }, self.ctx)
        self.assertTrue(drop)
        self.assertIn("intro video", reason)

    def test_no_degree_required_is_ok(self):
        drop, reason = pf.assess({
            "company": "Acme", "role": "Senior Software Engineer",
            "location": "Remote, United States", "workplace": "remote",
            "description": "No degree required. Bachelor's welcome but optional.",
        }, self.ctx)
        self.assertFalse(drop, reason)

    def test_handoff_ok_blocks_brazil_title(self):
        skipped = []
        ctx = prefilter_like(self.ctx)
        ok = bb.handoff_ok({"company": "Canals", "role": "Senior Software Engineer - Brazil",
                            "url": "https://example.com", "source": "test"}, skipped, ctx)
        self.assertFalse(ok)
        self.assertEqual(len(skipped), 1)
        self.assertIn("not US remote", skipped[0]["reason"])


def prefilter_like(ctx):
    return ctx


class DoneResult(unittest.TestCase):
    def test_result_md_records_per_role_skip_and_submit(self):
        root, home, queue = make_env()
        task = "T-21546"
        d = queue / "dispatch" / "claimed" / task
        d.mkdir(parents=True)
        sent = [
            {"company": "Canals", "role": "Senior Software Engineer - Brazil", "url": "https://a.example/1"},
            {"company": "Prompt", "role": "Senior Full Stack Engineer", "url": "https://a.example/2"},
        ]
        text = ("DONE T-21546\n"
                "0 submitted, 2 skipped. No personal details entered.\n"
                "1. SKIP-ADDRESS-OR-PHONE Canals: Senior Software Engineer, Brazil. Phone required.\n"
                "2. Prompt, Senior Full Stack Engineer: I could not verify answers.\n")
        report = hr.parse_done_report(text, sent)
        self.assertEqual(report["submitted"], 0)
        self.assertEqual(report["skipped"], 2)
        self.assertEqual({r["company"] for r in report["roles"] if r["status"] == "skipped"},
                         {"Canals", "Prompt"})
        runner.write_done_result(d, task, "dots", report, raw=text)
        body = (d / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("STATUS: SUCCESS", body)
        self.assertIn("DONE T-21546 received", body)
        self.assertIn("0 submitted, 2 skipped", body)
        self.assertIn("Canals", body)
        self.assertIn("skipped", body)
        self.assertIn("Prompt", body)
        self.assertTrue((d / "evidence" / "done-reply.txt").is_file())

    def test_record_dones_for_queue_writes_claimed_result(self):
        root, home, queue = make_env()
        task = "T-21076"
        d = queue / "dispatch" / "claimed" / task
        d.mkdir(parents=True)
        bs = {task: {"batch": task, "agent": "instinct",
                     "rows": [{"company": "NeoReach", "role": "Senior Data & AI Engineer",
                               "url": "https://jobs.workable.com/x"}]}}
        text = ("DONE T-21076. NeoReach, Senior Data & AI Engineer: SKIP-UNVERIFIED-ANSWERS.\n"
                "Nothing entered, uploaded or submitted.\n")
        updated = runner.record_dones_for_queue(queue, {task: text}, bs)
        self.assertIn(d, updated)
        body = (d / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("NeoReach", body)
        self.assertIn("skipped", body)


class ReconcileSkips(unittest.TestCase):
    def _mail(self, company, when):
        return {"id": f"m-{company}", "subject": f"Thank you for applying to {company}!", "snippet": "",
                "senders": [{"name": f"{company} Hiring Team", "email": "contact-ea53e4ff@example.com"}],
                "date": when.strftime("%a, %b %d, %Y, %I:%M %p")}

    def test_all_skipped_is_not_a_failed_confirmation(self):
        root, home, queue = make_env()
        now = dt.datetime(2026, 11, 26, 9, 0, tzinfo=ET)
        sent = now - dt.timedelta(hours=3)
        s = sent.strftime("%Y-%m-%d %H:%M:%S ET")
        rows = [[s, "T-100", "dots", f"Co{i}", "Eng", f"https://jobs.ashbyhq.com/co{i}/1", "sent"] for i in range(5)]
        _w(queue / "handoffs" / "sent.tsv", "".join("\t".join(r) + "\n" for r in rows))
        (queue / "dispatch" / "claimed" / "T-100").mkdir(parents=True)
        done = ("DONE T-100\n0 submitted, 5 skipped.\n"
                "1. SKIP-ADDRESS-OR-PHONE Co0: phone required.\n")
        res = hr.run(queue, now=now, mail=[], dones={"T-100": done})
        rec = next(r for r in res["records"] if r["batch"] == "T-100")
        self.assertEqual(rec["verdict"], "all-skipped")
        self.assertEqual(rec["skipped"], 5)
        self.assertEqual(rec["submitted"], 0)
        self.assertNotIn(("tune", "dots", "T-100"), res["actions"])
        # Skip variants are still recorded so those companies are not handed off again.
        self.assertTrue(hr.company_skipped(queue, "dots", "Co0"))
        body = (queue / "dispatch" / "claimed" / "T-100" / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("0 submitted, 5 skipped", body)

    def test_unconfirmed_submissions_still_tune(self):
        root, home, queue = make_env()
        now = dt.datetime(2026, 11, 26, 9, 0, tzinfo=ET)
        sent = now - dt.timedelta(hours=3)
        s = sent.strftime("%Y-%m-%d %H:%M:%S ET")
        rows = [[s, "T-200", "dots", f"Co{i}", "Eng", f"https://jobs.ashbyhq.com/co{i}/1", "sent"] for i in range(6)]
        _w(queue / "handoffs" / "sent.tsv", "".join("\t".join(r) + "\n" for r in rows))
        done = ("DONE T-200\n5 submitted, 1 skipped.\n"
                "1. SKIP-ADDRESS-OR-PHONE Co0: phone required.\n"
                "Co1 submitted. Co2 submitted. Co3 submitted. Co4 submitted. Co5 submitted.\n")
        res = hr.run(queue, now=now, mail=[], dones={"T-200": done})
        rec = next(r for r in res["records"] if r["batch"] == "T-200")
        self.assertEqual(rec["verdict"], "low")
        self.assertEqual(rec["skipped"], 1)
        self.assertEqual(rec["submitted"], 5)
        self.assertEqual(rec["confirmed"], 0)
        self.assertIn(("tune", "dots", "T-200"), res["actions"])
        self.assertTrue(hr.company_skipped(queue, "dots", "Co0"))


if __name__ == "__main__":
    unittest.main()
