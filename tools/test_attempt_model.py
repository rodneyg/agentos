#!/usr/bin/python3
"""Tests for required-volume math, lag windows, and bottleneck choice."""
from __future__ import annotations

import unittest

import attempt_model as am


class RequiredVolume(unittest.TestCase):
    def test_illustrative_1_percent_95_is_299(self):
        self.assertEqual(am.attempts_for(0.01, 0.95), 299)

    def test_illustrative_0_5_percent_95_is_598(self):
        self.assertEqual(am.attempts_for(0.005, 0.95), 598)

    def test_80_percent_at_1_percent_is_161(self):
        self.assertEqual(am.attempts_for(0.01, 0.80), 161)

    def test_lag_blocks_short_horizon(self):
        # 14-day lag cannot contribute to a 7-day result.
        self.assertIsNone(am.daily_required(322, 7, 14))
        self.assertEqual(am.productive_days(7, 14), 0)
        # 14-day lag into a 28-day horizon leaves 14 productive days.
        self.assertEqual(am.daily_required(322, 28, 14), 23)

    def test_in_session_lag_zero_uses_full_horizon(self):
        # 95% at 30% in-session: n = ceil(ln(0.05)/ln(0.7)) = 9
        self.assertEqual(am.attempts_for(0.30, 0.95), 9)
        self.assertEqual(am.daily_required(9, 7, 0), 2)

    def test_required_rows_label_basis(self):
        rows = am.required_table(am.PRIORS["consulting"])
        self.assertTrue(any(r["cannot_contribute"] and r["horizon_days"] == 7 for r in rows))
        self.assertTrue(all("assumed" in (r["rate_basis"] or "") for r in rows))


class BottleneckAndFunnels(unittest.TestCase):
    def test_self_tests_are_not_treated_as_broken_checkout(self):
        volume = {
            "classified": True,
            "self_generated": 49,
            "possible_real": 3,
            "raw_sessions": 52,
            "metrics_sessions": 3,
            "metrics_paid": 0,
        }
        funnels = am.build_funnels(None, None, volume, [])
        self.assertEqual(funnels["pathways"]["products"]["counts"]["delivered"], 3)
        self.assertEqual(funnels["pathways"]["products"]["counts"]["payments"], 0)
        neck = am.bottleneck(funnels, volume, None)
        self.assertEqual(neck["id"], "near-zero-real-buyer-traffic")
        self.assertIn("not a broken checkout", neck["summary"].lower())

    def test_bounces_are_not_delivered(self):
        sent = [
            {"to_norm": "a@example.com", "status": "sent", "task": "consult-ada", "offer": "ada", "company": "A"},
            {"to_norm": "b@example.com", "status": "bounced", "task": "consult-ada", "offer": "ada", "company": "B"},
        ]
        funnels = am.build_funnels(None, None, None, sent)
        self.assertEqual(funnels["pathways"]["consulting"]["counts"]["delivered"], 1)
        self.assertEqual(funnels["bounces_excluded"], 1)

    def test_overlapping_attempts_dedupe(self):
        rows = [
            {"company": "Emulait", "offer": "ada", "person": "team"},
            {"company": "Emulait", "offer": "ada", "person": "team"},
        ]
        self.assertEqual(len(am.dedupe_attempts("consulting", rows)), 1)

    def test_employment_delivered_uses_actioned_counts(self):
        summary = {"totals": [{"pipeline": "employment", "n": 777,
                               "awaiting_our_action": 286, "not_pursued": 30,
                               "advanced": 11, "converted": 0}]}
        funnels = am.build_funnels(None, summary, None, [])
        self.assertEqual(funnels["pathways"]["employment"]["counts"]["delivered"], 461)

    def test_employment_targets_do_not_change_apply_behavior(self):
        model = am.build(None, None, None, [])
        self.assertEqual(model["employment_apply_behavior"], "unchanged")
        for row in model["pathways"]["employment"]["required"]:
            self.assertEqual(row["apply_behavior"], "unchanged")
            self.assertTrue(row["cannot_contribute"] or row["rate_used"] is None)

    def test_brief_does_not_call_assumed_rate_measured(self):
        volume = {
            "classified": True, "self_generated": 49, "possible_real": 3,
            "raw_sessions": 52, "metrics_paid": 0,
        }
        model = am.build(None, None, volume, [])
        text = "\n".join(am.format_brief_section(model)).lower()
        self.assertIn("assumed", text)
        self.assertNotIn("measured r=0.005", text)
        self.assertIn("bottleneck", text)
        self.assertIn("investigations", text)


if __name__ == "__main__":
    unittest.main()
