#!/usr/bin/env python3
"""claude_feed keeps economic Claude work stocked until 06:00 ET."""
from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import claude_feed
import value_tier

ET = dt.timezone(dt.timedelta(hours=-5))


class CatalogTests(unittest.TestCase):
    def test_every_slug_is_economic_and_unique(self):
        items = claude_feed.catalog()
        slugs = [i["slug"] for i in items]
        self.assertGreaterEqual(len(slugs), 24)
        self.assertEqual(len(slugs), len(set(slugs)))
        for slug in slugs:
            self.assertTrue(value_tier.is_economic(f"T-19999-{slug}"), slug)
        total = sum(int(i["estimate"]) for i in items)
        self.assertGreaterEqual(total, 700)  # catalog plus reserve toward 6 AM

    def test_rules_cover_standing_constraints(self):
        text = claude_feed.RULES.lower()
        for needle in (
            "everyday chrome",
            "nov 26",
            "purchases",
            "safedose",
            "phantom",
            "Person-02",
            "Person-01",
            "company-04",
            "send_queue",
        ):
            self.assertIn(needle, text, needle)
        for item in claude_feed.catalog():
            self.assertGreaterEqual(int(item["estimate"]), 20)
            self.assertLessEqual(int(item["estimate"]), 40)


class WindowTests(unittest.TestCase):
    def test_in_window_evening_and_early_morning(self):
        self.assertTrue(claude_feed.in_feed_window(dt.datetime(2026, 11, 24, 20, 30, tzinfo=ET)))
        self.assertTrue(claude_feed.in_feed_window(dt.datetime(2026, 11, 25, 5, 59, tzinfo=ET)))
        self.assertFalse(claude_feed.in_feed_window(dt.datetime(2026, 11, 25, 6, 0, tzinfo=ET)))
        self.assertFalse(claude_feed.in_feed_window(dt.datetime(2026, 11, 25, 14, 0, tzinfo=ET)))


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("CLAUDE_TEST_TMPDIR"))
        self.q = Path(self.tmp.name)
        (self.q / "ready").mkdir()
        (self.q / "next-queue").mkdir()
        (self.q / "state").mkdir()
        self.home = self.q / "home"
        self.home.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_stocked_queue_is_left_alone(self):
        with patch.object(claude_feed, "ready_minutes", return_value=(180, [object(), object()])):
            rec = claude_feed.check(
                self.q,
                now=dt.datetime(2026, 11, 24, 21, 0, tzinfo=ET),
                home=self.home,
            )
        self.assertEqual(rec["action"], "stocked")
        self.assertEqual(rec["staged"], [])

    def test_outside_window_does_not_stage_unless_forced(self):
        staged = [{"id": "T-18802", "slug": "econ-scout-indiehackers-milestone-buyer-leads", "estimate": 30, "folder": None}]
        with patch.object(claude_feed, "ready_minutes", return_value=(0, [])), \
             patch.object(claude_feed, "_stage", return_value=staged):
            rec = claude_feed.check(
                self.q,
                now=dt.datetime(2026, 11, 25, 9, 0, tzinfo=ET),
                home=self.home,
            )
            self.assertEqual(rec["action"], "outside-window")
            rec2 = claude_feed.check(
                self.q,
                now=dt.datetime(2026, 11, 25, 9, 0, tzinfo=ET),
                force=True,
                dry_run=True,
                home=self.home,
            )
        self.assertEqual(rec2["action"], "staged")
        self.assertGreater(len(rec2["staged"]), 0)

    def test_existing_slugs_are_not_restaged(self):
        taken = claude_feed.catalog()[0]["slug"]
        folder = self.q / "ready" / f"T-18800-{taken}"
        folder.mkdir()
        (folder / "LANE").write_text("headless\n")
        have = claude_feed.existing_slugs(self.q, home=self.home)
        self.assertIn(taken, have)
        pending = [i for i in claude_feed.catalog() if i["slug"] not in have]
        self.assertNotIn(taken, [i["slug"] for i in pending])

    def test_low_supply_in_window_stages_via_mocked_stager(self):
        staged = [
            {"id": "T-18801", "slug": "econ-noncaptcha-ats-qualify-roles-and-drafts", "estimate": 35, "folder": None}
        ]

        def fake_stage(queue, specs, want_minutes, log, dry_run, when):
            self.assertGreater(want_minutes, 0)
            self.assertTrue(specs)
            return staged

        with patch.object(claude_feed, "ready_minutes", side_effect=[(0, []), (35, [object()])]), \
             patch.object(claude_feed, "_stage", fake_stage), \
             patch("overnight_topup.promote_staged", return_value={"promoted": 1}):
            rec = claude_feed.check(
                self.q,
                now=dt.datetime(2026, 11, 24, 21, 15, tzinfo=ET),
                home=self.home,
            )
        self.assertEqual(rec["action"], "staged")
        self.assertEqual(rec["staged_min"], 35)
        self.assertEqual(rec["promoted"], 1)
        self.assertEqual(rec["ready_econ_min_after"], 35)

    def test_check_with_log_none_does_not_crash_at_promote(self):
        staged = [{"id": "T-18803", "slug": "econ-scout-ask-hn-buyer-intent-leads", "estimate": 30, "folder": None}]
        with patch.object(claude_feed, "ready_minutes", side_effect=[(0, []), (30, [object()])]), \
             patch.object(claude_feed, "_stage", return_value=staged), \
             patch("overnight_topup.promote_staged") as promo:
            promo.return_value = {"promoted": 1}
            rec = claude_feed.check(
                self.q,
                now=dt.datetime(2026, 11, 24, 21, 30, tzinfo=ET),
                log=None,
                home=self.home,
            )
        self.assertEqual(rec["action"], "staged")
        promo.assert_called()
        args, kwargs = promo.call_args
        logfn = kwargs.get("log") if kwargs.get("log") is not None else (args[1] if len(args) > 1 else None)
        self.assertTrue(callable(logfn), "promote must receive a callable log, not None")
        logfn("watchdog", "dispatch-promote-skip", "ok")  # must not raise

    def test_noncaptcha_wording_does_not_trip_apply_draft_stop_lint(self):
        import stage_lint
        import overnight_topup as topup
        item = next(i for i in claude_feed.catalog() if "noncaptcha" in i["slug"])
        spec = claude_feed._specs_for([item])[0]
        # Simulate the TASK.md body the stager writes, including default constraints.
        body = spec["body"]
        self.assertNotRegex(body, r"(?i)submit applications")
        issue = stage_lint.apply_draft_stop_conflict(body, f"T-19999-{item['slug']}")
        self.assertIsNone(issue, issue)

    def test_generator_mints_unique_dated_economic_slices(self):
        have = {i["slug"] for i in claude_feed.catalog()}
        minted = claude_feed.mint_slices(have, 240, now=dt.datetime(2026, 11, 24, 21, 0, tzinfo=ET))
        self.assertGreaterEqual(sum(int(i["estimate"]) for i in minted), 240)
        slugs = [i["slug"] for i in minted]
        self.assertEqual(len(slugs), len(set(slugs)))
        for item in minted:
            self.assertRegex(item["slug"], r"-consult-leads-slice-20261124$", item["slug"])
            self.assertTrue(value_tier.is_economic(f"T-19999-{item['slug']}"), item["slug"])
            self.assertGreaterEqual(int(item["estimate"]), 20)
            self.assertLessEqual(int(item["estimate"]), 40)
        again = claude_feed.mint_slices(have | set(slugs), 240, now=dt.datetime(2026, 11, 24, 21, 0, tzinfo=ET))
        self.assertGreaterEqual(sum(int(i["estimate"]) for i in again), 240)
        again_slugs = [i["slug"] for i in again]
        self.assertEqual(len(again_slugs), len(set(again_slugs)))
        self.assertTrue(set(again_slugs).isdisjoint(set(slugs)))
        for item in again:
            self.assertRegex(item["slug"], r"-consult-leads-slice-20261124-s01$", item["slug"])
            self.assertTrue(value_tier.is_economic(f"T-19999-{item['slug']}"), item["slug"])
            self.assertGreaterEqual(int(item["estimate"]), 20)
            self.assertLessEqual(int(item["estimate"]), 40)




class ThemeHoldT1765uTests(unittest.TestCase):
    def test_ask_hn_not_minted_before_dec_1(self):
        before = claude_feed.mint_slices(set(), 10000, now=dt.datetime(2026, 11, 30, 21, 0, tzinfo=ET))
        self.assertFalse([i for i in before if "ask-hn-buyer" in i["slug"]])
        self.assertTrue(before)

    def test_ask_hn_minted_from_dec_1(self):
        after = claude_feed.mint_slices(set(), 10000, now=dt.datetime(2026, 12, 1, 7, 0, tzinfo=ET))
        self.assertTrue([i for i in after if "ask-hn-buyer" in i["slug"]])

    def test_theme_held_helper(self):
        self.assertTrue(claude_feed.theme_held("econ-scout-ask-hn-buyer-intent-leads", dt.datetime(2026, 11, 30, 12, 0, tzinfo=ET)))
        self.assertFalse(claude_feed.theme_held("econ-scout-wwr-senior", dt.datetime(2026, 11, 30, 12, 0, tzinfo=ET)))

if __name__ == "__main__":
    unittest.main()
