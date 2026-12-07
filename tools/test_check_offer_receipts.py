#!/usr/bin/env python3
"""Tests for check_offer_receipts.py. No network, no secrets."""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import check_offer_receipts as cor

ET = ZoneInfo("America/Detroit")


class FakeFetch:
    def __init__(self, by_plink):
        self.by_plink = by_plink

    def __call__(self, url, api_key):
        if "plink_1UdzdRHt9IYnE5Io3NkVFsTX" in url:
            return self.by_plink.get("inbox", {"data": [], "has_more": False})
        if "plink_1UdzdUHt9IYnE5IotPOncUKZ" in url:
            return self.by_plink.get("n8n", {"data": [], "has_more": False})
        return {"data": [], "has_more": False}


class ReceiptCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "state.json"
        self.addCleanup(self.tmp.cleanup)

    def test_kill_date_is_five_days_later_at_5pm_et(self):
        placed = datetime(2026, 11, 20, 16, 56, tzinfo=ET)
        kill = cor.kill_at_from_placement(placed)
        self.assertEqual(kill.isoformat(), "2026-11-25T17:00:00-05:00")

    def test_no_placement_does_not_kill_on_zero_paid(self):
        state = cor.default_state()
        v = cor.verdict_for(state, 0, datetime(2026, 11, 27, 17, 1, tzinfo=ET))
        self.assertEqual(v, "WAITING_PLACEMENT")

    def test_zero_paid_after_kill_date_is_kill(self):
        state = cor.default_state()
        cor.record_placement(state, datetime(2026, 11, 20, 16, 56, tzinfo=ET), ["https://www.fiverr.com/example"])
        v = cor.verdict_for(state, 0, datetime(2026, 11, 25, 17, 0, tzinfo=ET))
        self.assertEqual(v, "KILL")
        v_before = cor.verdict_for(state, 0, datetime(2026, 11, 25, 16, 59, tzinfo=ET))
        self.assertEqual(v_before, "PENDING")

    def test_one_paid_is_pass_even_after_kill_date(self):
        state = cor.default_state()
        cor.record_placement(state, datetime(2026, 11, 20, 16, 56, tzinfo=ET), [])
        v = cor.verdict_for(state, 1, datetime(2026, 11, 25, 17, 5, tzinfo=ET))
        self.assertEqual(v, "PASS")

    def test_check_counts_paid_sessions(self):
        state = cor.default_state()
        fake = FakeFetch({
            "inbox": {"data": [{"id": "cs_1", "payment_status": "paid", "amount_total": 14900}], "has_more": False},
            "n8n": {"data": [{"id": "cs_2", "payment_status": "open", "amount_total": 29900}], "has_more": False},
        })
        old = cor.os.environ.get("STRIPE_API_KEY")
        cor.os.environ["STRIPE_API_KEY"] = "sk_test_dummy"
        try:
            out = cor.check(state, datetime(2026, 11, 21, 17, 5, tzinfo=ET), fetch=fake)
        finally:
            if old is None:
                cor.os.environ.pop("STRIPE_API_KEY", None)
            else:
                cor.os.environ["STRIPE_API_KEY"] = old
        self.assertEqual(out["paid_total"], 1)
        self.assertEqual(out["by_link"]["inbox-fix-1120"]["paid_count"], 1)
        self.assertEqual(out["by_link"]["n8n-workflow-1120"]["paid_count"], 0)
        self.assertEqual(out["verdict"], "PASS")
        self.assertEqual(out["source"], "stripe")

    def test_missing_key_does_not_kill(self):
        state = cor.default_state()
        cor.record_placement(state, datetime(2026, 11, 20, 16, 56, tzinfo=ET), ["https://example.com"])
        old_a = cor.os.environ.pop("STRIPE_API_KEY", None)
        old_b = cor.os.environ.pop("STRIPE_SECRET_KEY", None)
        try:
            out = cor.check(state, datetime(2026, 11, 25, 17, 5, tzinfo=ET))
        finally:
            if old_a is not None:
                cor.os.environ["STRIPE_API_KEY"] = old_a
            if old_b is not None:
                cor.os.environ["STRIPE_SECRET_KEY"] = old_b
        self.assertEqual(out["verdict"], "UNCONFIRMED")
        self.assertEqual(out["source"], "none")

    def test_append_fiverr_urls_does_not_reset_kill_at(self):
        state = cor.default_state()
        cor.record_placement(
            state,
            datetime(2026, 11, 20, 17, 11, tzinfo=ET),
            ["https://www.reddit.com/r/forhire/comments/1y1gc5x/"],
        )
        self.assertEqual(state["placement_at"], "2026-11-20 17:11:00 ET")
        self.assertEqual(state["kill_at"], "2026-11-25 17:00:00 ET")
        cor.record_placement(
            state,
            datetime(2026, 11, 20, 18, 5, tzinfo=ET),
            [
                "https://www.fiverr.com/s/inbox-fix-example",
                "https://www.fiverr.com/s/n8n-example",
            ],
        )
        self.assertEqual(state["placement_at"], "2026-11-20 17:11:00 ET")
        self.assertEqual(state["kill_at"], "2026-11-25 17:00:00 ET")
        self.assertEqual(
            state["placement_urls"],
            [
                "https://www.reddit.com/r/forhire/comments/1y1gc5x/",
                "https://www.fiverr.com/s/inbox-fix-example",
                "https://www.fiverr.com/s/n8n-example",
            ],
        )



    def test_insufficient_exposure_blocks_premature_kill(self):
        state = cor.default_state()
        cor.record_placement(state, datetime(2026, 11, 20, 17, 11, tzinfo=ET), ["https://www.reddit.com/r/forhire/comments/1y1gc5x/"])
        v = cor.verdict_for(state, 0, datetime(2026, 11, 25, 17, 1, tzinfo=ET),
                            exposure={"possible_real": 0, "self_generated": 2, "visits": 0})
        self.assertEqual(v, "INSUFFICIENT_EXPOSURE")
        v_real = cor.verdict_for(state, 0, datetime(2026, 11, 25, 17, 1, tzinfo=ET),
                                 exposure={"possible_real": 3, "self_generated": 2, "visits": 0})
        self.assertEqual(v_real, "KILL")

if __name__ == "__main__":
    unittest.main()
