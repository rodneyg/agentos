"""Incident: Nov 22 2026 5:05 AM the odds loop rebuilt the funnels, cohorts and Odds Ledger from Jobs, Gmail and
Stripe snapshots about 31 hours old, and nothing said so. Only Grok connectors wrote funnels/inputs, so with
Grok idle the economic engine ran on stale data. A false "Interview requested" row (a receipt, not an interview)
also counted as an interview.

Fix: tools/econ_refresh.py refreshes Jobs, Gmail and Stripe on the Mini (no Grok), flags stale snapshots, failed
syncs, interview flags with no inbound evidence and ledger sends with no Gmail Sent record, and builds the
advance-first list. funnels.py excludes unsupported interview flags and reports data health in its weights.
All fetchers are injected here: no browser, network or Stripe key is used.
"""
import csv
import datetime as dt
import io
import json
import os
import unittest

from _rt import Base, run
import econ_refresh as er
import funnels as fn

ET = er.ET


def ts(now, hours_ago):
    return er.stamp(now - dt.timedelta(hours=hours_ago))


def jobs_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=er.JOBS_COLUMNS + ["Notes"], lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def many_rows(n, extra=()):
    rows = [{"Company": f"Co{i}", "Role": "Engineer", "URL": f"https://x.example/{i}", "Status": "Submitted",
             "Is application": "TRUE", "Confirmation": "TRUE"} for i in range(n)]
    return rows + list(extra)


class EconRefresh(Base):
    def setUp(self):
        super().setUp()
        self.now = dt.datetime(2026, 11, 22, 8, 0, tzinfo=ET)
        (self.queue / "funnels" / "inputs").mkdir(parents=True, exist_ok=True)

    def write(self, name, obj):
        (self.queue / "funnels" / "inputs" / name).write_text(json.dumps(obj), encoding="utf-8")

    def fresh_all(self, hours_old=1.0):
        a = ts(self.now, hours_old)
        self.write("jobs.meta.json", {"as_of": a})
        self.write("gmail_threads.json", {"as_of": a, "complete": True, "thread_ids": []})
        self.write("gmail_sent_threads.json", {"as_of": a, "complete": True, "thread_ids": []})
        self.write("stripe.json", {"as_of": a, "accounts": []})

    # --- stale snapshot must flag --------------------------------------------------------------
    def test_stale_snapshot_is_flagged_not_silent(self):
        self.fresh_all(hours_old=31)   # the Nov 22 5:05 AM situation
        rep = er.audit(self.queue, self.now)
        kinds = {(p["kind"], p["source"]) for p in rep["problems"]}
        for src in ("jobs", "gmail", "gmail_sent", "stripe"):
            self.assertIn(("stale", src), kinds)
        self.assertFalse(rep["ok"])

    def test_fresh_snapshot_is_ok(self):
        self.fresh_all(hours_old=1)
        rep = er.audit(self.queue, self.now)
        self.assertEqual([p for p in rep["problems"] if p["kind"] in {"stale", "missing"}], [])

    def test_funnels_refuse_old_snapshot_but_accept_new(self):
        self.fresh_all(hours_old=31)
        (self.queue / "funnels" / "inputs" / "jobs.csv").write_text(jobs_csv(many_rows(5)), encoding="utf-8")
        data, problem = fn.load_snapshot(self.queue, "jobs.meta.json", self.now)
        self.assertIsNone(data)
        self.assertIn("stale", problem)
        self.fresh_all(hours_old=2)
        data, problem = fn.load_snapshot(self.queue, "jobs.meta.json", self.now)
        self.assertIsNotNone(data)

    # --- refresh writes true timestamps; failures never overwrite or hide ------------------------
    def test_refresh_jobs_writes_fresh_as_of(self):
        fetch = lambda req: {"ok": True, "csv": jobs_csv(many_rows(80))}
        ok, detail = er.refresh_jobs(self.queue, self.now, fetch)
        self.assertTrue(ok, detail)
        meta = json.loads((self.queue / "funnels" / "inputs" / "jobs.meta.json").read_text())
        self.assertEqual(meta["as_of"], er.stamp(self.now))
        self.assertEqual(meta["rows"], 80)

    def test_failed_sync_is_recorded_and_old_snapshot_kept(self):
        self.fresh_all(hours_old=20)
        old = (self.queue / "funnels" / "inputs" / "jobs.meta.json").read_text()
        bad = lambda req: {"ok": False, "error": "gmail not signed in"}
        out = er.run(self.queue, ["jobs"], now=self.now, fetch=bad, do_recompute=False,
                     alert=lambda *a, **k: None)
        self.assertFalse(out["refresh"]["jobs"]["ok"])
        self.assertEqual((self.queue / "funnels" / "inputs" / "jobs.meta.json").read_text(), old)
        kinds = {(p["kind"], p["source"]) for p in out["health"]["problems"]}
        self.assertIn(("failed_sync", "jobs"), kinds)
        self.assertIn(("stale", "jobs"), kinds)

    def test_shrunken_or_headerless_jobs_export_is_refused(self):
        er.refresh_jobs(self.queue, self.now, lambda req: {"ok": True, "csv": jobs_csv(many_rows(100))})
        ok, detail = er.refresh_jobs(self.queue, self.now, lambda req: {"ok": True, "csv": jobs_csv(many_rows(60))})
        self.assertFalse(ok)
        self.assertIn("shrank", detail)
        ok, detail = er.refresh_jobs(self.queue, self.now, lambda req: {"ok": True, "csv": "a,b\n1,2\n"})
        self.assertFalse(ok)

    def test_gmail_refresh_requires_recent_days(self):
        def fetch(req):
            res = {}
            for q in req["queries"]:
                res[q["key"]] = {"rows": [{"id": "1a00000000000020", "senders": [], "subject": "x", "date": ""}],
                                 "total": 1, "complete": False, "error": "read 0 of 1"}
            return {"ok": True, "results": res}
        ok, detail = er.refresh_gmail(self.queue, self.now, fetch)
        self.assertFalse(ok)
        self.assertFalse((self.queue / "funnels" / "inputs" / "gmail_threads.json").exists())

    def test_gmail_refresh_builds_threads_and_sent(self):
        def fetch(req):
            res = {}
            for q in req["queries"]:
                day, kind = q["key"].split("|")
                tid = ("1a" + day.replace("-", "") + ("0" if kind == "inbound" else "1")).ljust(16, "0")[:16]
                rows = [] if kind == "interview" else [{"id": tid, "senders": [{"email": "contact-1022b0c3@example.com", "name": "A"}], "subject": "s",
                                           "date": ""}]
                res[q["key"]] = {"rows": rows, "total": len(rows), "complete": True, "error": ""}
            return {"ok": True, "results": res}
        ok, detail = er.refresh_gmail(self.queue, self.now, fetch)
        self.assertTrue(ok, detail)
        g = json.loads((self.queue / "funnels" / "inputs" / "gmail_threads.json").read_text())
        self.assertEqual(g["as_of"], er.stamp(self.now))
        self.assertTrue(g["complete"])
        self.assertEqual(len(g["thread_ids"]), er.GMAIL_WINDOW_DAYS)

    def test_gmail_rows_not_read_is_never_a_complete_empty_day(self):
        # Dec 2 2026: Dec 1 inbound was saved as 0 rows, total None, complete, while Gmail listed 17 threads.
        total = {"v": None}

        def fetch(req):
            return {"ok": True, "results": {q["key"]: {"rows": [], "total": total["v"], "complete": True, "error": ""}
                                            for q in req["queries"]}}
        for v in (None, 2):
            total["v"] = v
            ok, detail = er.refresh_gmail(self.queue, self.now, fetch)
            self.assertFalse(ok)
            self.assertIn("0 rows read", detail)
        self.assertFalse((self.queue / "funnels" / "inputs" / "gmail-days.json").exists())
        total["v"] = 0  # Gmail says "No messages matched": a real empty day
        ok, detail = er.refresh_gmail(self.queue, self.now, fetch)
        self.assertTrue(ok, detail)

    def test_gmail_bad_empty_day_in_cache_is_read_again(self):
        old = (self.now.date() - dt.timedelta(days=10)).isoformat()
        self.write("gmail-days.json", {"days": {old: {"inbound": {"complete": True, "total": None, "rows": []},
                                                      "sent": {"complete": True, "total": 0, "rows": []}}}})
        asked = []

        def fetch(req):
            asked.extend(q["key"] for q in req["queries"])
            return {"ok": True, "results": {q["key"]: {"rows": [], "total": 0, "complete": True} for q in req["queries"]}}
        ok, detail = er.refresh_gmail(self.queue, self.now, fetch)
        self.assertTrue(ok, detail)
        self.assertIn(old + "|inbound", asked)
        self.assertNotIn(old + "|sent", asked)

    # --- stripe: no key is a failed sync, never a fabricated zero; keys never leak --------------
    def test_stripe_without_key_is_failed_sync(self):
        for k in er.KEY_ENV:
            os.environ.pop(k, None)
        ok, detail = er.refresh_stripe(self.queue, self.now, keys=[])
        self.assertFalse(ok)
        self.assertIn("no Stripe key", detail)
        self.assertFalse((self.queue / "funnels" / "inputs" / "stripe.json").exists())

    def test_stripe_refresh_counts_and_hides_key(self):
        key = "rk" + "_live_" + "A1b2C3d4E5f6"
        calls = []

        def getter(path, k, params):
            calls.append((path, k))
            if path.endswith("sessions"):
                return {"data": [{"id": "cs_1", "created": 1795226232, "status": "complete", "payment_status": "paid",
                                  "amount_total": 29900, "payment_link": "plink_x", "customer_details": {"email": "contact-0f9a0b89@example.com"}},
                                 {"id": "cs_2", "created": 1795226300, "status": "open", "payment_status": "unpaid",
                                  "amount_total": 29900, "payment_link": "plink_x"}], "has_more": False}
            return {"data": [{"id": "ch_1", "paid": True, "status": "succeeded", "amount": 29900, "amount_refunded": 0,
                              "customer": "cus_1"}], "has_more": False}
        ok, detail = er.refresh_stripe(self.queue, self.now, getter=getter, keys=[key])
        self.assertTrue(ok, detail)
        self.assertNotIn(key, detail)
        s = json.loads((self.queue / "funnels" / "inputs" / "stripe.json").read_text())
        self.assertEqual(s["as_of"], er.stamp(self.now))
        self.assertEqual(s["accounts"][0]["checkout_sessions"], 2)
        self.assertEqual(s["accounts"][0]["paid_sessions"], 1)
        self.assertEqual(s["accounts"][0]["charges_amount_minor"], 29900)
        self.assertNotIn(key, json.dumps(s))

    def test_stripe_key_file_must_be_private(self):
        p = self.queue / ".stripe-api-key"
        fake_key = "rk" + "_live_" + ("X" * 24)
        p.write_text(fake_key + "\n")
        os.chmod(p, 0o644)
        self.assertEqual(er.load_stripe_keys(self.queue, env={}), [])
        os.chmod(p, 0o600)
        self.assertEqual(er.load_stripe_keys(self.queue, env={}), [fake_key])

    # --- wrong stage: a receipt is not an interview ---------------------------------------------
    def stage_fixture(self):
        rows = many_rows(60, extra=[
            {"Company": "Storm8", "Role": "Senior Software Engineer", "URL": "https://storm8.example/1", "Status": "Applied",
             "Stage": "Interview requested", "Is application": "TRUE", "Last update": "2026-11-21"},
            {"Company": "Company-11", "Role": "Staff Engineer", "URL": "https://company-11.example/1", "Status": "Interviewing",
             "Stage": "Interviewing", "Is application": "TRUE", "Last update": "2026-11-21"}])
        (self.queue / "funnels" / "inputs" / "jobs.csv").write_text(jobs_csv(rows), encoding="utf-8")
        self.write("gmail_threads_detail.json", {"as_of": ts(self.now, 1), "complete": True, "threads": [
            {"id": "1a00000000000001", "senders": [{"email": "contact-bd0893e7@example.com", "name": "Storm8"}],
             "subject": "Thank you for applying to Storm8", "date": ""},
            {"id": "1a00000000000002", "senders": [{"email": "contact-db274088@example.com", "name": "Person-37"}],
             "subject": "Company-11 Availability Request | Hiring Manager Interview", "date": ""}]})

    def test_receipt_only_interview_flag_is_flagged(self):
        self.stage_fixture()
        a = er.stage_audit(self.queue, self.now)
        self.assertTrue(a["checked"])
        names = [u["company"] for u in a["unsupported"]]
        self.assertEqual(names, ["Storm8"])

    def test_skipped_row_with_onsite_in_reason_is_not_an_interview_flag(self):
        """Alert Dec 1 2026: Company-24, Status SKIP-PAY/DEGREE/ONSITE, Stage Not submitted, was flagged wrong_stage."""
        self.stage_fixture()
        p = self.queue / "funnels" / "inputs" / "jobs.csv"
        rows = list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8"))))
        rows.append({"Company": "Company-24", "Role": "Sr. Product Engineer", "URL": "https://company-24.example/1",
                     "Status": "SKIP-PAY/DEGREE/ONSITE", "Stage": "Not submitted", "Last update": "2026-11-28"})
        p.write_text(jobs_csv(rows), encoding="utf-8")
        names = [u["company"] for u in er.stage_audit(self.queue, self.now)["unsupported"]]
        self.assertNotIn("Company-24", names)
        self.assertEqual(names, ["Storm8"])

    def test_jobs_fetch_retries_once_on_cdp_refused(self):
        er.CDP_RETRY_WAIT_S = 0
        calls = []
        def fetch(req):
            calls.append(1)
            if len(calls) == 1:
                return {"ok": False, "error": "browserType.connectOverCDP: connect ECONNREFUSED 127.0.0.1:9460"}
            return {"ok": True, "csv": jobs_csv(many_rows(60))}
        ok, _ = er.refresh_jobs(self.queue, self.now, fetch=fetch)
        self.assertTrue(ok)
        self.assertEqual(len(calls), 2)
        calls.clear()
        ok, msg = er.refresh_jobs(self.queue, self.now, fetch=lambda r: (calls.append(1), {"ok": False, "error": "other"})[1])
        self.assertFalse(ok)
        self.assertEqual(len(calls), 1)

    def test_fetch_retries_once_on_cdp_timeout(self):
        er.CDP_RETRY_WAIT_S = 0
        err = "browserType.connectOverCDP: Timeout 30000ms exceeded."
        calls = []
        def fetch(req):
            calls.append(1)
            return {"ok": False, "error": err} if len(calls) == 1 else {"ok": True}
        self.assertTrue(er.fetch_retry(fetch, {"kind": "gmail"})["ok"])
        self.assertEqual(len(calls), 2)
        calls.clear()
        self.assertFalse(er.fetch_retry(lambda r: (calls.append(1), {"ok": False, "error": "Timeout elsewhere"})[1], {})["ok"])
        self.assertEqual(len(calls), 1)

    def test_stage_audit_does_not_run_on_stale_gmail(self):
        self.stage_fixture()
        self.write("gmail_threads_detail.json", {"as_of": ts(self.now, 30), "complete": True, "threads": []})
        self.assertFalse(er.stage_audit(self.queue, self.now)["checked"])

    def test_funnel_excludes_unsupported_interview(self):
        self.stage_fixture()
        self.fresh_all(hours_old=1)
        # funnels reads the real clock inside tools; give it the same fixed time
        res = fn.jobs_funnel(self.queue, self.now)
        seg = res["segments"]["all"]
        self.assertEqual(seg["interviews"].value, 1)   # Company-11 counts, Storm8 does not
        self.assertIn("excluded", seg["interviews"].note)

    # --- missing receipts ----------------------------------------------------------------------
    def test_send_without_gmail_sent_record_is_flagged(self):
        self.write("gmail_sent_threads.json", {"as_of": ts(self.now, 1), "complete": True,
                                               "thread_ids": ["1a00000000000020"]})
        hdr = "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"
        rows = ["2026-11-21 10:00\tcontact-a9bd6b6f@example.com\ts\t\tcontact-a9bd6b6f@example.com\ts\t1a00000000000020\t1a00000000000020\tgmail-sent\tT-1\tsent",
                "2026-11-21 11:00\tcontact-8f74ae66@example.com\ts\t\tcontact-8f74ae66@example.com\ts\t1a1fffffffffffff\t1a1fffffffffffff\tgmail-sent\tT-2\tsent",
                "2026-11-21 12:00\tnik\ts\t\tNik\ts\t\t2-OWQzM2JmNjUt\tlinkedin\tT-3\tsent"]
        (self.queue / "sent-ledger.tsv").write_text(hdr + "\n".join(rows) + "\n", encoding="utf-8")
        out = er.receipt_audit(self.queue, self.now)
        missing = [m["task"] for m in out["sends_missing_sent_record"]]
        self.assertEqual(missing, ["T-2"])
        self.assertEqual(out.get("non_gmail_sends_not_checked"), 1)

    # --- advance-first prioritization -----------------------------------------------------------
    def test_advance_first_ranks_real_threads_and_skips_receipts(self):
        self.write("gmail_sent_threads.json", {"as_of": ts(self.now, 1), "complete": True, "thread_ids": []})
        d = self.now.strftime("%a, %b %d, %Y, 7:00 AM")
        threads = [
            {"id": "1a00000000000010", "senders": [{"email": "contact-b0636481@example.com", "name": "Recruiter"}], "subject": "Interview availability", "date": d},
            {"id": "1a00000000000011", "senders": [{"email": "contact-994145fa@example.com", "name": "GH"}], "subject": "Application received", "date": d},
            {"id": "1a00000000000012", "senders": [{"email": "contact-1f1cecd2@example.com", "name": "X"}], "subject": "Your Perpay Verification Code", "date": d},
            {"id": "1a00000000000013", "senders": [{"email": "contact-2a225aa0@example.com", "name": "Store Owner"}], "subject": "Re: Support link accessibility", "date": d},
        ]
        self.write("gmail_threads_detail.json", {"as_of": ts(self.now, 1), "complete": True, "threads": threads})
        (self.queue / "sent-ledger.tsv").write_text(
            "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"
            "2026-11-21 10:00\tcontact-35a0ea6a@example.com\ts\t\tcontact-35a0ea6a@example.com\ts\t1a00000000000013\t1a00000000000013\tgmail-sent\tT-1\tsent\n")
        out = er.build_advance_first(self.queue, self.now)
        subjects = [i["subject"] for i in out["awaiting_action"]]
        self.assertEqual(subjects, ["Interview availability", "Re: Support link accessibility"])
        self.assertEqual(out["awaiting_action"][0]["owner"], "draft-for-rodney")
        w = fn.apply_advance_first(self.queue, self.now, {"weights": {s: 1.0 for s in fn.STREAMS}, "why": {},
                                                          "guidance": {s: [] for s in fn.STREAMS}})
        self.assertGreater(w["weights"]["opportunity"], 1.0)
        self.assertTrue(any("Advance first" in g for g in w["guidance"]["opportunity"]))
        self.assertLess(w["internal_task_share_cap"], 0.33)

    def test_new_active_opportunity_thread_flags_once_and_never_sends(self):
        self.write("gmail_sent_threads.json", {"as_of": ts(self.now, 1), "complete": True, "thread_ids": []})
        d = self.now.strftime("%a, %b %d, %Y, 7:00 AM")
        self.write("gmail_threads_detail.json", {"as_of": ts(self.now, 1), "complete": True, "threads": [
            {"id": "1a00000000000020", "senders": [{"email": "contact-3a102f39@example.com", "name": "Person-05"}],
             "subject": "Invitation: Company-05 intro call @ Wed Nov 25, 2:30pm", "date": d}]})
        af = er.build_advance_first(self.queue, self.now)
        self.assertEqual(af["awaiting_action"][0]["owner"], "rodney-first")
        calls = []
        alert = lambda q, kind, reason, **k: calls.append((kind, k))
        self.assertEqual(er.flag_new_active_threads(self.queue, af, alert=alert), ["1a00000000000020"])
        self.assertEqual(er.flag_new_active_threads(self.queue, af, alert=alert), [])   # once
        self.assertEqual(calls, [("ACTIVE-OPPORTUNITY", {"send_imsg": False})])

    def test_weights_report_data_problems(self):
        er.write_health(self.queue, {"generated": er.stamp(self.now), "ok": False,
                                     "problems": [{"kind": "stale", "source": "gmail", "detail": "x"}]})
        w = fn.apply_advance_first(self.queue, self.now, {"weights": {s: 1.0 for s in fn.STREAMS}, "why": {},
                                                          "guidance": {s: [] for s in fn.STREAMS}})
        self.assertIn("stale:gmail", w["data_health"])
        self.assertTrue(any("DATA PROBLEM" in g for g in w["guidance"]["jobs"]))

    # --- active opportunities are never economic-outreach targets -------------------------------
    def test_active_opportunities_blocked_from_outreach(self):
        import relationship_guard as rg
        idx = rg.RelationshipIndex()
        rg.load_standing(idx)
        text = " ".join(" ".join([r.name, *r.emails, *r.companies]) for r in idx.records).lower()
        for needle in ("company-05", "contact-3a102f39@example.com", "company-06", "Person-06", "company-04", "company-01",
                       "Person-02", "Person-01", "formerco", "partnerco"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    run()
