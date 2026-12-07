#!/usr/bin/env python3
"""Tests for tools/funnels.py: real-source funnels, unknown-not-zero, weights, sheet honesty."""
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
import funnels as fn  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))
NOW = dt.datetime(2026, 11, 20, 22, 0, tzinfo=ET)
NO_VOUCH = (None, "test: no vouch")
NO_GH = lambda args: "[]"  # noqa: E731

JOB_COLS = ["Company", "Role", "URL", "Status", "Date", "Stage", "Last update", "Next step / owner / deadline",
            "Applied date", "Is application", "Confirmation", "Recruiter reply", "Interview process"]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _jobs(q: Path, rows: list[dict], as_of: str = "2026-11-20T21:00:00-05:00") -> None:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=JOB_COLS)
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in JOB_COLS})
    _write(q / "funnels" / "inputs" / "jobs.csv", buf.getvalue())
    _write(q / "funnels" / "inputs" / "jobs.meta.json", json.dumps({"as_of": as_of}))


class UnknownIsNotZero(unittest.TestCase):
    def test_missing_sources_are_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            res = fn.compute_all(q, now=NOW, vouch=NO_VOUCH, gh_runner=NO_GH)
            jobs = res["funnels"]["jobs"]["segments"]["all"]
            self.assertIsNone(jobs["applications"].value)
            self.assertEqual(jobs["applications"].show(), "unknown")
            rel = res["funnels"]["relationships"]["segments"]["all"]
            self.assertIsNone(rel["replies"].value)
            rev = res["funnels"]["revenue"]["segments"]["all"]
            self.assertIsNone(rev["interested_buyers"].value)
            for row in fn.rows_for(res["funnels"])[1:]:
                if row[3] == "unknown":
                    self.assertTrue(row[5], "unknown values still name a source")

    def test_stale_snapshot_is_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [{"Company": "A", "Role": "iOS", "Is application": "TRUE"}], as_of="2026-11-17T08:00:00-05:00")
            seg = fn.jobs_funnel(q, NOW)["segments"]["all"]
            self.assertIsNone(seg["applications"].value)
            self.assertIn("stale", seg["applications"].note)


class JobsFunnel(unittest.TestCase):
    def test_counts_by_category_and_source(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [
                {"Company": "A", "Role": "Senior iOS Engineer", "URL": "https://job-boards.greenhouse.io/a/1",
                 "Is application": "TRUE", "Recruiter reply": "TRUE", "Interview process": "TRUE"},
                {"Company": "B", "Role": "Applied AI Engineer", "URL": "https://jobs.ashbyhq.com/b/2",
                 "Status": "Rejected", "Is application": "TRUE"},
                {"Company": "C", "Role": "Staff Engineer", "URL": "https://jobs.lever.co/c/3", "Status": "Submitted"},
                {"Company": "D", "Role": "Staff Engineer", "URL": "https://x.com/d", "Status": "Skipped"},
                {"Company": "E", "Role": "Android Lead", "URL": "https://myworkday.com/e", "Stage": "Offer",
                 "Is application": "TRUE"},
            ])
            segs = fn.jobs_funnel(q, NOW)["segments"]
            self.assertEqual(segs["all"]["applications"].value, 4)
            self.assertEqual(segs["all"]["recruiter_replies"].value, 2)  # reply + offer implies reply
            self.assertEqual(segs["all"]["interviews"].value, 1)
            self.assertEqual(segs["all"]["offers"].value, 1)
            self.assertEqual(segs["all"]["rejections"].value, 1)
            self.assertEqual(segs["role:mobile"]["applications"].value, 2)
            self.assertEqual(segs["source:greenhouse"]["recruiter_replies"].value, 1)
            self.assertIn("Jobs Sheet", segs["all"]["applications"].source)


class JobsFunnelYesFlag(unittest.TestCase):
    def test_yes_counts_as_an_application(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _jobs(q, [
                {"Company": "A", "Role": "Senior iOS Engineer", "URL": "https://job-boards.greenhouse.io/a/1",
                 "Is application": "Yes", "Recruiter reply": "TRUE"},
                {"Company": "B", "Role": "Staff Engineer", "URL": "https://jobs.lever.co/b/2",
                 "Is application": "TRUE"},
            ])
            seg = fn.jobs_funnel(q, NOW)["segments"]["all"]
            self.assertEqual(seg["applications"].value, 2)
            self.assertEqual(seg["recruiter_replies"].value, 1)


class Relationships(unittest.TestCase):
    def test_replies_from_gmail_threads_and_exclusions(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            hdr = "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"
            rows = [
                "2026-11-19 10:00\ta@x\tq\t\ta@x\tQuick hello about the X role\tm1\tt1\tgmail-sent-backfill\t\tsent",
                "2026-11-19 10:01\tb@x\tq\t\tb@x\tQuick hello about the Y role\tm2\tt2\tgmail-sent-backfill\t\tsent",
                "2026-11-19 12:00\ta@x\tq\t\ta@x\tRe: Quick hello about the X role\tm3\tt1\tgmail-sent\t\tsent",
                "2026-11-19 13:00\tc@x\tq\t\tc@x\tRe: Your note\tm4\tt9\tgmail-sent\t\tsent",
                "2026-11-19 14:00\tmiles\t\t\tmiles\tThanks\tli\tLI-1\tlinkedin\t\tsent",
            ]
            _write(q / "sent-ledger.tsv", hdr + "\n".join(rows) + "\n")
            _write(q / "funnels" / "inputs" / "gmail_threads.json",
                   json.dumps({"as_of": "2026-11-20T21:00:00-05:00", "thread_ids": ["t1", "t9"]}))
            segs = fn.relationships_funnel(q, NOW)["segments"]
            self.assertEqual(segs["all"]["outreach_sent"].value, 2)   # reply-in-thread and LinkedIn excluded
            self.assertEqual(segs["all"]["replies"].value, 1)
            self.assertEqual(segs["all"]["conversations"].value, 1)   # we followed up in t1
            self.assertIsNone(segs["campaign:linkedin"]["replies"].value)


class OutreachFairness(unittest.TestCase):
    def _seg(self, sent, rep, msent, mrep):
        return {"outreach_sent": fn.M(sent, "s"), "replies": fn.M(rep, "s"),
                "mature_sent": fn.M(msent, "s"), "mature_replies": fn.M(mrep, "s")}

    def test_young_campaign_is_not_scrapped(self):
        f = {"relationships": {"segments": {"campaign:young": self._seg(10, 0, 0, 0),
                                            "campaign:old": self._seg(10, 0, 9, 0)}}}
        lines = " ".join(fn.build_guidance(f, [])["opportunity"])
        self.assertIn("old (0 of 9", lines)
        self.assertNotIn("young", lines)


class Weights(unittest.TestCase):
    def _f(self, apps, replies):
        return {"jobs": {"segments": {"all": {"applications": fn.M(apps, "s"), "recruiter_replies": fn.M(replies, "s")}}}}

    def test_reply_rate_raises_jobs_weight(self):
        w = fn.compute_weights(self._f(100, 4), [])
        self.assertGreater(w["weights"]["jobs"], 1.0)
        w = fn.compute_weights(self._f(100, 0), [])
        self.assertLess(w["weights"]["jobs"], 1.0)
        self.assertGreaterEqual(w["weights"]["jobs"], fn.WEIGHT_MIN)

    def test_unknown_stays_neutral(self):
        w = fn.compute_weights(self._f(None, None), [])
        self.assertEqual(w["weights"]["jobs"], 1.0)

    def test_fairness_rule_on_channels(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            hdr = "date_et\tproduct\tchannel\taction_type\tstatus\tlive_url\tticket_id\towner_agent\tcost\tresult_metrics\tnotes\tsource\tlog_key\n"
            lines = []
            for i in range(5):  # 5 tries, 1 angle: keep testing
                lines.append(f"2026-11-19\tVouch\tFewTries\tpost\tlive\t\tT-{i}\t\t\t0 replies\t\t\t")
            for i in range(10):  # 10 tries, 2 angles, 0 outcomes: less
                prod = "Vouch" if i % 2 else "SafeDose"
                lines.append(f"2026-11-19\t{prod}\tDead\tpost\tlive\t\tT-{i}\t\t\t0 replies, 0 clicks\t\t\t")
            lines.append("2026-11-19\tVouch\tWorks\tlisting\tlive\t\tT-99\t\t\t3 installs\t\t\t")
            _write(q / "distribution-log.tsv", hdr + "\n".join(lines) + "\n")
            v = {x["channel"]: x["verdict"] for x in fn.channel_verdicts(q)}
            self.assertEqual(v["FewTries"], "keep-testing")
            self.assertEqual(v["Dead"], "less")
            self.assertEqual(v["Works"], "more")


class SheetHonesty(unittest.TestCase):
    def test_no_token_is_skipped_not_ok(self):
        with tempfile.TemporaryDirectory() as td:
            res = fn.publish_sheet(Path(td), {"Funnels": [["a"]]}, token="")
            self.assertEqual(res["status"], "SKIPPED")

    def test_write_with_token(self):
        calls = []

        class Resp:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return io.BytesIO(json.dumps(self.payload).encode())

            def __exit__(self, *a):
                return False

        def opener(req, timeout=30):
            calls.append((req.get_method(), req.full_url))
            if req.get_method() == "GET":
                return Resp({"sheets": [{"properties": {"title": "Funnels"}}]})
            return Resp({"updatedRange": "Funnels!A1:B2"})

        with tempfile.TemporaryDirectory() as td:
            res = fn.publish_sheet(Path(td), {"Funnels": [["a", None]], "Utilization (useful)": [["b"]]},
                                   token="t", urlopen_fn=opener)
        self.assertEqual(res["status"], "OK")
        self.assertTrue(any(":batchUpdate" in u for _, u in calls), "missing tab is created")

    def test_write_error_is_error(self):
        def opener(req, timeout=30):
            raise OSError("boom")
        with tempfile.TemporaryDirectory() as td:
            res = fn.publish_sheet(Path(td), {"Funnels": [["a"]]}, token="t", urlopen_fn=opener)
        self.assertEqual(res["status"], "ERROR")


class Utilization(unittest.TestCase):
    def test_useful_minutes_over_capacity(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            _write(q / "GEMINI_CAP", "2\n")
            _write(q / "dispatch" / "measured-cap.txt", "HEADLESS_CAP=4\n")
            hdr = "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded\n"
            rows = [
                "T-1\tT-1\t1\theadless\t2026-11-20T20:00:00-05:00\t2026-11-20T21:00:00-05:00\tRUN_OK\tscript\tPASS\t\t\t/h/T-1-vouch-fix\t",
                "T-2\tT-2\t1\theadless\t2026-11-20T20:00:00-05:00\t2026-11-20T20:30:00-05:00\tRUN_OK\tscript\tFAIL\t\t\t/h/T-2-x\t",
                "T-3\tT-3\t1\tgemini\t2026-11-20T21:00:00-05:00\t2026-11-20T21:30:00-05:00\tRUN_OK\tscript\tPASS\t\t\t/h/T-3-smoke-test\t",
            ]
            _write(q / "dispatch" / "attempts.tsv", hdr + "\n".join(rows) + "\n")
            u = fn.useful_utilization(q, NOW, hours=2)
            self.assertEqual(u["lanes"]["headless"]["useful_min"], 60)
            self.assertEqual(u["lanes"]["headless"]["busy_min"], 90)
            self.assertEqual(u["lanes"]["gemini"]["useful_min"], 0)  # smoke excluded
            self.assertEqual(u["lanes"]["headless"]["capacity_min"], 4 * 120)
            self.assertIsNone(u["external"]["instinct"]["useful_min"])



class RevenueFunnelClassification(unittest.TestCase):
    def test_revenue_funnel_excludes_self_generated_checkout_sessions(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            inp = q / "funnels" / "inputs"
            inp.mkdir(parents=True)
            _write(inp / "stripe.json", json.dumps({
                "as_of": NOW.isoformat(),
                "source": "Stripe test snapshot",
                "accounts": [{"id": "acct_1", "checkout_sessions": 5, "customers_paid": 0, "charges": 0, "charges_amount_minor": 0}],
            }))
            _write(inp / "checkout-sessions.json", json.dumps([
                {"id": f"cs_{i}", "created_et": "2026-11-20 20:56:56 ET", "status": "expired", "payment_status": "unpaid", "amount": 29900, "client_reference_id": "index_hero"}
                for i in range(4)
            ] + [
                {"id": "cs_real", "created_et": "2026-11-16 06:49:29 ET", "status": "expired", "payment_status": "unpaid", "amount": 2900}
            ]))
            rev = fn.revenue_funnel(q, NOW)
            co = rev["segments"]["all"]["checkout_opened"]
            self.assertEqual(co.value, 1)
            self.assertIn("excluded", co.note)

    def test_revenue_funnel_falls_back_to_raw_when_unclassified(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            inp = q / "funnels" / "inputs"
            inp.mkdir(parents=True)
            _write(inp / "stripe.json", json.dumps({
                "as_of": NOW.isoformat(),
                "source": "Stripe test snapshot",
                "accounts": [{"id": "acct_1", "checkout_sessions": 5, "customers_paid": 0, "charges": 0, "charges_amount_minor": 0}],
            }))
            rev = fn.revenue_funnel(q, NOW)
            co = rev["segments"]["all"]["checkout_opened"]
            self.assertEqual(co.value, 5)
            self.assertIn("includes agent link checks", co.note)


if __name__ == "__main__":
    unittest.main()
