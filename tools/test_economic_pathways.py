#!/usr/bin/python3
"""Tests for tools/economic_pathways.py: five levels, verdicts, silence, no future cash."""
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
import economic_pathways as ep  # noqa: E402
import test_opportunity_cohorts as toc  # noqa: E402

ET = toc.ET
NOW = toc.NOW


class FiveLevels(unittest.TestCase):
    def test_submitted_is_opportunity_created_not_cash(self):
        o = {"pipeline": "employment", "stages_reached": ["listed", "submitted"], "converted": False,
             "advanced_open": False, "stage": "submitted"}
        self.assertEqual(ep.economic_level(o), "opportunity_created")

    def test_reply_is_externally_validated(self):
        o = {"pipeline": "employment", "stages_reached": ["listed", "submitted", "recruiter_reply"],
             "converted": False, "advanced_open": True, "stage": "recruiter_reply"}
        self.assertEqual(ep.economic_level(o), "externally_validated")

    def test_offer_is_commitment_not_money(self):
        o = {"pipeline": "employment", "stages_reached": ["listed", "submitted", "recruiter_reply", "interview", "offer"],
             "converted": True, "advanced_open": False, "stage": "offer"}
        self.assertEqual(ep.economic_level(o), "economic_commitment")

    def test_distributed_only_is_not_external_validation(self):
        o = {"pipeline": "products", "key": "product:vouch", "name": "Vouch",
             "stages_reached": ["developed", "published", "distributed"],
             "converted": False, "advanced_open": True, "stage": "distributed"}
        self.assertEqual(ep.economic_level(o), "opportunity_created")
        visited = dict(o, stages_reached=o["stages_reached"] + ["visited"], stage="visited")
        self.assertEqual(ep.economic_level(visited), "externally_validated")

    def test_zero_paid_sessions_are_not_money_earned(self):
        o = {"pipeline": "products", "key": "product:checkout-sessions",
             "stages_reached": ["checkout_started"], "converted": False, "converted_count": 0,
             "unit_count": 52, "advanced_open": True, "stage": "checkout_started", "name": "Stripe checkout"}
        self.assertEqual(ep.economic_level(o), "externally_validated")
        self.assertEqual(ep.cash_received({"products": {"paid": 0, "stripe": {"as_of": "2026-11-20"}}}
                                         )["paid_sessions_plus_charges"], 0)


class VerdictsAndSilence(unittest.TestCase):
    def test_employment_is_delayed_not_ineffective(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            toc._jobs(q, [
                {"Company": "NewCo", "Role": "iOS", "Is application": "TRUE",
                 "Applied date": "2026-11-20", "Status": "Submitted"},
                {"Company": "TalkCo", "Role": "Principal Engineer, Mobile",
                 "Is application": "TRUE", "Applied date": "2026-11-13",
                 "Status": "Tech assessment Nov 18", "Stage": "Interviewing",
                 "Recruiter reply": "TRUE", "Interview process": "TRUE"},
            ])
            result = oc.collect(q, NOW)
            v = ep.employment_verdict(result["opps"], result["sources"], result["windows"])
            self.assertEqual(v["verdict"], "functioning_with_delayed_results")
            self.assertNotIn("ineffective", v["verdict"])

    def test_unsent_consulting_is_incomplete(self):
        v = ep.consulting_verdict([], "consulting:agent-reliability", ep.OFFERS[0])
        self.assertEqual(v["verdict"], "incomplete")
        self.assertIn("Outreach has not executed", v["why"])

    def test_unpaid_checkout_is_ineffective_conversion_not_maturation(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            toc._jobs(q, [])
            (q / "funnels" / "inputs").mkdir(parents=True, exist_ok=True)
            (q / "funnels" / "inputs" / "stripe.json").write_text(json.dumps({
                "as_of": "2026-11-20T21:40:00-05:00", "source": "test",
                "window_start": "2026-11-01",
                "accounts": [{"checkout_sessions": 52, "paid_sessions": 0, "charges": 0}],
            }))
            result = oc.collect(q, NOW)
            vs = {v["pathway"]: v for v in ep.product_verdict(result["opps"], result["sources"])}
            self.assertEqual(vs["products:checkout"]["verdict"], "ineffective")
            self.assertIn("in-session", vs["products:checkout"]["why"])

    def test_classified_self_tests_are_incomplete_demand(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            toc._jobs(q, [])
            (q / "funnels" / "inputs").mkdir(parents=True, exist_ok=True)
            (q / "funnels" / "inputs" / "stripe.json").write_text(json.dumps({
                "as_of": "2026-11-20T21:40:00-05:00", "source": "test",
                "window_start": "2026-11-01",
                "accounts": [{"checkout_sessions": 52, "paid_sessions": 0, "charges": 0}],
            }))
            sessions = [{
                "id": f"cs_self_{i}",
                "created": 1795234616,
                "created_et": "2026-11-20 20:56:56 ET",
                "status": "expired", "payment_status": "unpaid",
                "amount": 29900, "payment_link": "plink_test",
                "client_reference_id": "index_hero", "metadata": {},
            } for i in range(20)]
            sessions.append({
                "id": "cs_iso_1", "created": 1794821369,
                "created_et": "2026-11-16 06:49:29 ET",
                "status": "expired", "payment_status": "unpaid",
                "amount": 2900, "payment_link": "plink_iso",
                "client_reference_id": None, "metadata": {},
            })
            (q / "funnels" / "inputs" / "checkout-sessions.json").write_text(json.dumps(sessions))
            result = oc.collect(q, NOW)
            vs = {v["pathway"]: v for v in ep.product_verdict(result["opps"], result["sources"])}
            self.assertEqual(vs["products:checkout"]["verdict"], "incomplete")
            self.assertIn("self-tests", vs["products:checkout"]["why"])
            self.assertIn("not a broken", vs["products:checkout"]["why"])

    def test_employment_silence_uses_our_window_and_is_not_failure(self):
        rule = ep.silence_rule({"n": 4, "p90_days": 6.4, "window_days": 7}, "employment")
        self.assertFalse(rule["treat_as_failure"])
        self.assertEqual(rule["meaningful_silence_days"], 14)
        self.assertEqual(rule["basis"], "our_data_plus_floor")

    def test_consulting_silence_without_observations_is_benchmark_only(self):
        rule = ep.silence_rule({"n": 0, "window_days": None}, "consulting")
        self.assertFalse(rule["treat_as_failure"])
        self.assertEqual(rule["basis"], "external_benchmark_only")

    def test_leading_indicator_marks_small_samples(self):
        rows = ep.leading_indicators([
            {"pipeline": "employment", "stages_reached": ["listed", "submitted", "confirmed", "recruiter_reply"],
             "converted": False, "advanced_open": True},
        ])
        conf = [r for r in rows if r["slice"] == "submitted with confirmation"][0]
        self.assertEqual(conf["n"], 1)
        self.assertIn("too small", conf["note"])

    def test_ledger_never_prints_future_cash_as_received(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            toc._jobs(q, [{"Company": "A", "Role": "iOS", "Is application": "TRUE",
                           "Applied date": "2026-11-20", "Status": "Submitted"}])
            result = oc.collect(q, NOW)
            jobs, _, _ = oc.read_jobs(q, NOW)
            econ = ep.build(result, jobs)
            self.assertEqual(econ["cash_received"]["paid_sessions_plus_charges"], 0)
            text = "\n".join(" ".join(r) for r in ep.ledger_values(econ)).lower()
            self.assertNotIn("odds increased", text)
            self.assertIn("cash received", text)
            queued = []
            ep.queue_ledger(q, econ, enqueue=lambda queue, o: queued.append(o))
            self.assertEqual(queued[0]["range"].find("Odds Ledger") > 0 or "Odds Ledger" in queued[0]["range"], True)
            # every money amount cell in five-level rows is 0
            self.assertIn("future money is never reported as cash", text)


if __name__ == "__main__":
    unittest.main()
