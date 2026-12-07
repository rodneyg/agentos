#!/usr/bin/python3
"""Tests for checkout session classification and metric exclusion."""
from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import checkout_classify as cc

ET = cc.ET


def row(ts, *, cref="", status="expired", payment_status="unpaid", amount=29900,
        plink="plink_1UcbJ5Ht9IYnE5IoYF5qK9Eu", meta=None):
    when = ts if isinstance(ts, dt.datetime) else dt.datetime(2026, 11, 20, 12, 0, tzinfo=ET)
    if isinstance(ts, str):
        when = cc.parse_et(ts)
    return {
        "id": f"cs_test_{int(when.timestamp())}_{cref or 'x'}_{amount}",
        "created": int(when.timestamp()),
        "created_et": when.strftime("%Y-%m-%d %H:%M:%S ET"),
        "status": status,
        "payment_status": payment_status,
        "amount": amount,
        "payment_link": plink,
        "client_reference_id": cref or None,
        "metadata": meta or {},
    }


class Classify(unittest.TestCase):
    def test_agent_test_prefix_is_self_generated(self):
        rows = [row("2026-11-16 06:49:29", cref="agent-test-parity")]
        out = cc.classify_sessions(rows)
        self.assertEqual(out[0]["classification"], "self_generated")
        self.assertIn("agent-test", out[0]["classification_reason"])

    def test_placement_cref_alone_is_not_self_generated(self):
        rows = [row("2026-11-16 06:49:29", cref="index_hero")]
        out = cc.classify_sessions(rows)
        self.assertEqual(out[0]["classification"], "possible_real")

    def test_experiment_metadata_alone_is_not_self_generated(self):
        rows = [row("2026-11-16 06:49:29",
                    meta={"experiment": "SAF-119", "source": "x-replies"})]
        out = cc.classify_sessions(rows)
        self.assertEqual(out[0]["classification"], "possible_real")

    def test_known_t1462_window(self):
        rows = [row("2026-11-20 20:56:56", cref="index_hero")]
        out = cc.classify_sessions(rows)
        self.assertEqual(out[0]["classification"], "self_generated")
        self.assertIn("T-1462", out[0]["classification_reason"])

    def test_known_t12849_window(self):
        rows = [row("2026-11-23 22:41:41", cref="index_hero")]
        out = cc.classify_sessions(rows)
        self.assertEqual(out[0]["classification"], "self_generated")
        self.assertIn("T-12849", out[0]["classification_reason"])


    def test_known_t11255_window(self):
        rows = [row("2026-11-21 21:59:24", cref="index_hero")]
        out = cc.classify_sessions(rows)
        self.assertEqual(out[0]["classification"], "self_generated")
        self.assertIn("T-11255", out[0]["classification_reason"])

    def test_burst_of_three_is_self_generated(self):
        base = dt.datetime(2026, 11, 18, 16, 19, 6, tzinfo=ET)
        rows = [
            row(base),
            row(base + dt.timedelta(seconds=26)),
            row(base + dt.timedelta(seconds=52)),
        ]
        out = cc.classify_sessions(rows)
        self.assertTrue(all(r["classification"] == "self_generated" for r in out))

    def test_two_near_simultaneous_are_self_generated(self):
        base = dt.datetime(2026, 11, 19, 11, 10, 3, tzinfo=ET)
        rows = [row(base), row(base + dt.timedelta(seconds=2))]
        out = cc.classify_sessions(rows)
        self.assertTrue(all(r["classification"] == "self_generated" for r in out))

    def test_isolated_unpaid_is_possible_real(self):
        rows = [row("2026-11-16 06:49:29")]
        out = cc.classify_sessions(rows)
        self.assertEqual(out[0]["classification"], "possible_real")

    def test_metrics_exclude_self_generated(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            inp = q / "funnels" / "inputs"
            inp.mkdir(parents=True)
            base = dt.datetime(2026, 11, 20, 20, 56, 56, tzinfo=ET)
            sessions = [row(base + dt.timedelta(seconds=i), cref="index_hero") for i in range(5)]
            sessions.append(row("2026-11-16 06:49:29"))  # isolated
            (inp / "checkout-sessions.json").write_text(json.dumps(sessions))
            stripe = {"accounts": [{"checkout_sessions": 6, "paid_sessions": 0, "charges": 0}]}
            vol = cc.volume_for_metrics(q, stripe)
            self.assertTrue(vol["classified"])
            self.assertEqual(vol["self_generated"], 5)
            self.assertEqual(vol["possible_real"], 1)
            self.assertEqual(vol["metrics_sessions"], 1)
            self.assertEqual(vol["metrics_paid"], 0)

    def test_unclassified_snapshot_keeps_raw_counts(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            stripe = {"accounts": [
                {"checkout_sessions": 51, "paid_sessions": 0, "charges": 0},
                {"checkout_sessions": 1, "paid_sessions": 0, "charges": 0},
            ]}
            vol = cc.volume_for_metrics(q, stripe)
            self.assertFalse(vol["classified"])
            self.assertEqual(vol["metrics_sessions"], 52)
            self.assertIn("should not be read as proven buyer demand", vol["note"])


if __name__ == "__main__":
    unittest.main()
