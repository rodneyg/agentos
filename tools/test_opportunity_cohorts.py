#!/usr/bin/python3
"""Tests for tools/opportunity_cohorts.py: delayed outcomes, windows, conversions."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import opportunity_cohorts as oc  # noqa: E402
import funnels as fn  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))
NOW = dt.datetime(2026, 11, 21, 10, 30, tzinfo=ET)

JOB_COLS = [
    "Company", "Role", "URL", "Status", "Date", "Stage",
    "Last update", "Next step / owner / deadline", "Applied date",
    "Is application", "Confirmation", "Recruiter reply", "Interview process",
]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _jobs(q: Path, rows: list[dict], as_of: str = "2026-11-20T21:33:00-05:00") -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=JOB_COLS)
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in JOB_COLS})
    _write(q / "funnels" / "inputs" / "jobs.csv", buf.getvalue())
    _write(q / "funnels" / "inputs" / "jobs.meta.json", json.dumps({
        "as_of": as_of, "source": "test Jobs Sheet snapshot",
    }))


def _sent(q: Path, rows: list[dict]) -> None:
    fields = ["sent_at_et", "to_norm", "subject_norm", "body_hash", "to", "subject",
              "gmail_message_id", "thread_id", "source", "task", "status"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, delimiter="\t")
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in fields})
    _write(q / "sent-ledger.tsv", buf.getvalue())


def _gmail(q: Path, thread_ids: list[str], as_of: str = "2026-11-20T21:45:00-05:00") -> None:
    _write(q / "funnels" / "inputs" / "gmail_threads.json", json.dumps({
        "as_of": as_of, "source": "test Gmail snapshot", "complete": True,
        "thread_ids": thread_ids, "message_count": len(thread_ids),
    }))


class ParseDates(unittest.TestCase):
    def test_nov_day_and_iso(self):
        d = oc.parse_date("Nov 15", default_year=2026)
        self.assertEqual(d.date(), dt.date(2026, 11, 15))
        d2 = oc.parse_date("2026-11-03")
        self.assertEqual(d2.date(), dt.date(2026, 11, 3))
        self.assertEqual(oc.iso_week(d2), "2026-W45")
        self.assertIsNone(oc.parse_date(""))


class ApplicationFlags(unittest.TestCase):
    def test_yes_and_true_both_submitted(self):
        yes = {"Is application": "Yes", "Applied date": "2026-11-16", "Status": "", "Stage": ""}
        true = {"Is application": "TRUE", "Applied date": "2026-11-16", "Status": "", "Stage": ""}
        no = {"Is application": "FALSE", "Status": "Drafted", "Stage": "Drafted"}
        self.assertTrue(oc.is_submitted(yes))
        self.assertTrue(oc.is_submitted(true))
        self.assertFalse(oc.is_submitted(no))
        self.assertTrue(oc.is_held(no))

    def test_application_received_without_flag_is_submitted(self):
        row = {"Is application": "", "Status": "Application received", "Stage": "", "Confirmation": "TRUE"}
        self.assertTrue(oc.is_submitted(row))

    def test_rejected_is_failed_and_submitted(self):
        row = {"Is application": "TRUE", "Status": "Rejected", "Stage": "Rejected", "Applied date": "2026-11-03"}
        self.assertTrue(oc.is_submitted(row))
        self.assertTrue(oc.is_failed(row))


class WindowsAndOutcomes(unittest.TestCase):
    def test_window_from_observed_response_times(self):
        opps = [
            {"response_days": 2},
            {"response_days": 4},
            {"response_days": 10},
            {"response_days": None},
        ]
        w = oc.response_window(opps)
        self.assertEqual(w["n"], 3)
        self.assertEqual(w["median_days"], 4)
        self.assertEqual(w["window_days"], 9)  # ceil(linear-interpolation p90 of 2,4,10 = 8.8)
        self.assertIn("p90", w["rule"])

    def test_small_sample_uses_max_not_invented_p90(self):
        w = oc.response_window([{"response_days": 3}, {"response_days": 6}])
        self.assertEqual(w["n"], 2)
        self.assertEqual(w["window_days"], 6)
        self.assertIn("small sample", w["rule"])

    def test_no_observations_does_not_invent_a_window(self):
        w = oc.response_window([{"response_days": None}])
        self.assertEqual(w["n"], 0)
        self.assertIsNone(w["window_days"])
        self.assertEqual(oc.classify_outcome({
            "converted": False, "failed": False, "not_pursued": False,
            "advanced_open": False, "age_days": 20,
            "pipeline": "consulting", "stages_reached": ["prospect", "outreach_sent"],
        }, w), "open_no_window")

    def test_failed_vs_not_yet_matured_vs_unresolved(self):
        w = {"window_days": 7}
        submitted = {"pipeline": "employment", "stages_reached": ["listed", "submitted"]}
        failed = {**submitted, "failed": True, "converted": False, "not_pursued": False, "advanced_open": False, "age_days": 2}
        young = {**submitted, "failed": False, "converted": False, "not_pursued": False, "advanced_open": False, "age_days": 3}
        old = {**submitted, "failed": False, "converted": False, "not_pursued": False, "advanced_open": False, "age_days": 14}
        interview = {**submitted, "failed": False, "converted": False, "not_pursued": False, "advanced_open": True, "age_days": 14}
        offer = {**submitted, "failed": False, "converted": True, "not_pursued": False, "advanced_open": False, "age_days": 14}
        self.assertEqual(oc.classify_outcome(failed, w), "failed")
        self.assertEqual(oc.classify_outcome(young, w), "not_yet_matured")
        self.assertEqual(oc.classify_outcome(old, w), "unresolved_past_window")
        self.assertEqual(oc.classify_outcome(interview, w), "advanced")
        self.assertEqual(oc.classify_outcome(offer, w), "converted")


    def test_unsubmitted_listed_is_awaiting_our_action(self):
        w = {"window_days": 7}
        listed = {"failed": False, "converted": False, "not_pursued": False,
                  "advanced_open": False, "age_days": 2, "pipeline": "employment",
                  "stages_reached": ["listed"]}
        held = dict(listed, stages_reached=["listed", "held"])
        self.assertEqual(oc.classify_outcome(listed, w), "awaiting_our_action")
        self.assertEqual(oc.classify_outcome(held, w), "awaiting_our_action")
        submitted = dict(listed, stages_reached=["listed", "submitted"])
        self.assertEqual(oc.classify_outcome(submitted, w), "not_yet_matured")

    def test_inbound_reply_without_application_is_advanced_not_submitted(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [{
                "Company": "Company-01", "Role": "AI Product Engineer",
                "Is application": "FALSE", "Recruiter reply":
                "2026-11-19 LinkedIn: invited Rodney to discuss AI product engineering roles",
                "Date": "2026-11-19",
            }])
            result = oc.collect(q, NOW)
            emp = [o for o in result["opps"] if o["pipeline"] == "employment"]
            self.assertEqual(len(emp), 1)
            self.assertNotIn("submitted", emp[0]["stages_reached"])
            self.assertIn("recruiter_reply", emp[0]["stages_reached"])
            self.assertEqual(emp[0]["outcome"], "advanced")


class EmploymentCohorts(unittest.TestCase):
    def test_yes_true_rejection_and_recent_apply(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [
                {"Company": "OldCo", "Role": "iOS", "Is application": "TRUE",
                 "Applied date": "2026-11-03", "Status": "Rejected", "Stage": "Rejected",
                 "Last update": "2026-11-06", "Recruiter reply": "TRUE"},
                {"Company": "NewCo", "Role": "Staff Engineer", "Is application": "Yes",
                 "Applied date": "2026-11-20", "Status": "Submitted", "Stage": "Applied",
                 "Confirmation": "TRUE"},
                {"Company": "HoldCo", "Role": "Android", "Is application": "FALSE",
                 "Status": "Drafted", "Stage": "Drafted", "Date": "Nov 19"},
                {"Company": "TalkCo", "Role": "Principal Engineer, Mobile",
                 "Is application": "TRUE", "Applied date": "2026-11-13",
                 "Status": "Tech assessment Nov 18 11:30 AM ET", "Stage": "Interviewing",
                 "Last update": "2026-11-18", "Recruiter reply": "TRUE",
                 "Interview process": "TRUE"},
            ])
            result = oc.collect(q, NOW)
            emp = [o for o in result["opps"] if o["pipeline"] == "employment"]
            by = {o["name"].split(" /")[0]: o for o in emp}
            self.assertEqual(by["OldCo"]["outcome"], "failed")
            self.assertEqual(by["OldCo"]["response_days"], 3)
            self.assertEqual(by["NewCo"]["outcome"], "not_yet_matured")
            self.assertIn("submitted", by["NewCo"]["stages_reached"])
            self.assertIn("confirmed", by["NewCo"]["stages_reached"])
            self.assertEqual(by["HoldCo"]["stage"], "held")
            self.assertEqual(by["HoldCo"]["cohort_week"], "2026-W47")  # Nov 19
            self.assertEqual(by["TalkCo"]["outcome"], "advanced")
            self.assertEqual(by["TalkCo"]["stage"], "interview")
            # Window comes from observed 3d and 5d replies.
            w = result["windows"]["employment"]
            self.assertEqual(w["n"], 2)
            self.assertEqual(w["window_days"], 5)
            # listed -> submitted: 4 listed, 3 submitted (HoldCo held)
            hops = [c for c in oc.stage_conversions(result["opps"])
                    if c["pipeline"] == "employment" and c["from_stage"] == "listed"
                    and c["to_stage"] == "submitted" and c["subset"] == "all"]
            self.assertEqual(len(hops), 1)
            self.assertEqual(hops[0]["reached_from"], 4)
            self.assertEqual(hops[0]["reached_to"], 3)
            notes = " ".join(result["sources"]["employment"]["notes"])
            self.assertIn("Yes", notes)

    def test_stale_jobs_snapshot_is_still_used_and_labeled(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [{"Company": "A", "Role": "iOS", "Is application": "TRUE",
                       "Applied date": "2026-11-01"}],
                  as_of="2026-11-17T08:00:00-05:00")
            # funnels.py would call this unknown; cohorts still count it.
            result = oc.collect(q, NOW)
            emp = [o for o in result["opps"] if o["pipeline"] == "employment"]
            self.assertEqual(len(emp), 1)
            fresh = result["sources"]["employment"]["freshness"]
            self.assertTrue(fresh["stale"])
            self.assertIn("stale", fresh["problem"])


class ConsultingAndRelationships(unittest.TestCase):
    def test_consulting_note_vs_job_followup_vs_investor(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [])
            _sent(q, [
                {"sent_at_et": "2026-11-20 05:39", "to_norm": "contact-0c40715a@example.com",
                 "to": "contact-0c40715a@example.com", "subject": "Quick mobile load note for Toone",
                 "subject_norm": "quick mobile load note for toone",
                 "thread_id": "t-consult", "status": "sent", "source": "gmail-sent-backfill"},
                {"sent_at_et": "2026-11-20 05:46", "to_norm": "contact-fa4cc2b6@example.com",
                 "to": "contact-fa4cc2b6@example.com", "subject": "Quick hello about the Product Engineer role",
                 "subject_norm": "quick hello about the product engineer role",
                 "thread_id": "t-job", "status": "sent", "source": "gmail-sent-backfill"},
                {"sent_at_et": "2026-11-20 07:15", "to_norm": "contact-b52a939e@example.com",
                 "to": "contact-b52a939e@example.com", "subject": "That call", "subject_norm": "that call",
                 "thread_id": "t-inv", "status": "sent", "source": "investor-reconnect-1120"},
            ])
            _gmail(q, ["t-consult", "t-inv"])
            result = oc.collect(q, NOW)
            cons = [o for o in result["opps"] if o["pipeline"] == "consulting"]
            rel = [o for o in result["opps"] if o["pipeline"] == "relationships"]
            emp = [o for o in result["opps"] if o["pipeline"] == "employment"]
            self.assertEqual(len(cons), 1)
            self.assertEqual(cons[0]["stage"], "reply")
            self.assertIn("prospect", cons[0]["stages_reached"])
            self.assertEqual(len(rel), 1)
            self.assertEqual(rel[0]["stage"], "reply")
            # Job follow-ups are not a second employment opportunity.
            self.assertEqual(emp, [])
            self.assertTrue(oc.is_employment_followup({
                "subject": "Quick hello about the Product Engineer role",
                "source": "gmail-sent-backfill", "status": "sent",
            }))


class ProductCheckout(unittest.TestCase):
    def test_checkout_sessions_zero_paid_is_observed_not_projected(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [])
            _write(q / "products.tsv",
                   "key\tname\tkind\turl\taliases\trepo\tvercel\texpect\tforbid\tprobe\tloop\n"
                   "safedose\tSafeDose\tlive\thttps://safedose.example/\t\t"
                   "rodneyg/SafeDose\tsafe-dose\tSafeDose\t\t\tyes\n")
            _write(q / "funnels" / "inputs" / "stripe.json", json.dumps({
                "as_of": "2026-11-20T21:40:00-05:00",
                "source": "Stripe connector test",
                "window_start": "2026-11-01",
                "accounts": [
                    {"label": "A", "checkout_sessions": 51, "paid_sessions": 0, "charges": 0},
                    {"label": "B", "checkout_sessions": 1, "paid_sessions": 0, "charges": 0},
                ],
            }))
            _write(q / "funnels" / "inputs" / "usage_safedose.json", json.dumps({
                "as_of": "2026-11-21T12:06:34+00:00",
                "source": "Vercel Web Analytics (production)",
                "visitors": 1, "pageviews": 6,
            }))
            result = oc.collect(q, NOW)
            prod = [o for o in result["opps"] if o["pipeline"] == "products"]
            names = {o["name"]: o for o in prod}
            self.assertIn("SafeDose", names)
            self.assertIn("visited", names["SafeDose"]["stages_reached"])
            chk = names[[n for n in names if n.startswith("Stripe checkout")][0]]
            self.assertEqual(chk["unit_count"], 52)
            self.assertEqual(chk["converted_count"], 0)
            self.assertFalse(chk["converted"])
            hops = [c for c in oc.stage_conversions(result["opps"])
                    if c["pipeline"] == "products" and c["from_stage"] == "checkout_started"
                    and c["to_stage"] == "paid" and c["subset"] == "all"]
            self.assertEqual(hops[0]["reached_from"], 52)
            self.assertEqual(hops[0]["reached_to"], 0)
            self.assertEqual(hops[0]["rate_pct"], 0.0)

    def test_classified_sessions_exclude_self_generated(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [])
            _write(q / "funnels" / "inputs" / "stripe.json", json.dumps({
                "as_of": "2026-11-20T21:40:00-05:00", "source": "test",
                "window_start": "2026-11-01",
                "accounts": [{"checkout_sessions": 52, "paid_sessions": 0, "charges": 0}],
            }))
            sessions = []
            # 17 simultaneous self-tests (T-1462 window)
            for i in range(17):
                sessions.append({
                    "id": f"cs_self_{i}",
                    "created": 1795234616 + (i % 16),
                    "created_et": "2026-11-20 20:56:56 ET",
                    "status": "expired", "payment_status": "unpaid",
                    "amount": 29900, "payment_link": "plink_test",
                    "client_reference_id": "index_hero", "metadata": {},
                })
            sessions.append({
                "id": "cs_iso_1",
                "created": 1794821369,
                "created_et": "2026-11-16 06:49:29 ET",
                "status": "expired", "payment_status": "unpaid",
                "amount": 2900, "payment_link": "plink_iso",
                "client_reference_id": None, "metadata": {},
            })
            _write(q / "funnels" / "inputs" / "checkout-sessions.json", json.dumps(sessions))
            result = oc.collect(q, NOW)
            chk = [o for o in result["opps"] if o.get("key") == "product:checkout-sessions"][0]
            self.assertEqual(chk["unit_count"], 1)
            self.assertEqual(chk["converted_count"], 0)
            self.assertEqual(chk["evidence"]["self_generated"], 17)
            self.assertEqual(chk["evidence"]["possible_real"], 1)


class SheetAndLocal(unittest.TestCase):
    def test_sheet_values_and_enqueue_do_not_claim_odds(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [{"Company": "A", "Role": "iOS", "Is application": "TRUE",
                       "Applied date": "2026-11-20", "Status": "Submitted"}])
            queued = []
            result = oc.collect(q, NOW)
            oc.write_local(q, result)
            self.assertTrue((q / "funnels" / "opportunity-cohorts.tsv").is_file())
            summary = json.loads((q / "funnels" / "opportunity-cohorts-summary.json").read_text())
            self.assertIn("windows", summary)
            self.assertIn("conversions", summary)
            text = "\n".join(" ".join(r) for r in oc.sheet_values(result)).lower()
            self.assertNotIn("odds increased", text)
            self.assertNotIn("1%", text)
            self.assertIn("not-yet-matured", text)
            self.assertIn("unresolved past window is not a failure", text)
            op = oc.queue_sheet(q, result, enqueue=lambda queue, o: queued.append(o))
            self.assertEqual(len(queued), 1)
            self.assertEqual(op["spreadsheet_id"], fn.PROOF_SHEET)
            self.assertIn("Opportunity Cohorts", op["range"])
            self.assertEqual(len(op["values"]), oc.SUMMARY_ROWS)
            self.assertEqual(len(op["values"][0]), oc.SUMMARY_COLS)

    def test_missing_sources_do_not_invent_zeros_as_complete(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            result = oc.collect(q, NOW)
            emp_info = result["sources"]["employment"]
            self.assertTrue(emp_info["freshness"]["problem"])
            self.assertEqual(emp_info["rows"], 0)
            totals = {t["pipeline"]: t for t in oc.pipeline_totals(result["opps"])}
            self.assertEqual(totals["employment"]["n"], 0)
            # products may be 0 with no registry; that is absence, named in sources.
            self.assertIn("employment", result["sources"])


if __name__ == "__main__":
    unittest.main()
