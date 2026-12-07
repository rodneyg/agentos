#!/usr/bin/env python3
"""Tests for tools/distribution_log.py."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from shutil import copyfile

import distribution_log as dl


class ClassifyTests(unittest.TestCase):
    def test_forhire_offer_is_distribution(self):
        text = "Instinct replies DONE on T-1829 with live Fiverr and r/forhire URLs"
        info = dl.classify(text)
        self.assertIsNotNone(info)
        self.assertIn("r/forhire", info["channels"])
        self.assertIn("Fiverr", info["channels"])
        self.assertEqual(info["action_types"]["r/forhire"], "offer")

    def test_product_hunt_submission(self):
        text = "Schedule the Vouch Product Hunt launch for Tue Nov 24 and save the live URL"
        info = dl.classify(text, product_area="Vouch")
        self.assertIsNotNone(info)
        self.assertEqual(info["product"], "Vouch")
        self.assertIn("Product Hunt", info["channels"])
        self.assertEqual(info["action_types"]["Product Hunt"], "submission")

    def test_hn_who_is_hiring_is_not_distribution(self):
        text = "HN Who is hiring (Nov 2026): 8 mobile roles with email apply"
        self.assertIsNone(dl.classify(text, product_area="Jobs"))

    def test_reddit_job_application_is_not_distribution(self):
        text = "Apply: Reddit Staff Android, Company-27 Staff iOS, Toast Staff Android"
        self.assertIsNone(dl.classify(text, product_area="Jobs"))

    def test_vouch_engineering_test_is_not_distribution(self):
        text = "Vouch: automated sign and verify test of Hacker News comments"
        self.assertIsNone(dl.classify(text, product_area="Vouch"))

    def test_show_hn_draft_is_distribution(self):
        text = "Vouch Show HN draft for Rodney (draft only)"
        info = dl.classify(text, product_area="Vouch")
        self.assertIsNotNone(info)
        self.assertIn("Hacker News", info["channels"])
        self.assertEqual(info["action_types"]["Hacker News"], "post")

    def test_directory_submit_generic(self):
        text = "Vouch: submit to 10 sourced free directories and verify"
        info = dl.classify(text, product_area="Distribution")
        self.assertIsNotNone(info)
        self.assertTrue("Directory" in info["channels"] or info["channels"])

    def test_non_distribution_code_ticket(self):
        text = "Open a PR that adds Playwright coverage for the checkout form and run npm test"
        self.assertIsNone(dl.classify(text, product_area="SafeDose", task_type="code"))


class LogLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name) / "agent-queue"
        self.queue.mkdir()
        self.ready = self.queue / "ready"
        self.ready.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _write_ticket(self, folder: Path, title: str, body: str, result: str | None = None, lane: str = "headless"):
        folder.mkdir(parents=True)
        (folder / "TASK.md").write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
        (folder / "LANE").write_text(lane + "\n", encoding="utf-8")
        if result is not None:
            (folder / "RESULT.md").write_text(result, encoding="utf-8")
        return folder

    def test_create_distribution_ticket_appears(self):
        folder = self._write_ticket(
            self.ready / "T-9001-vouch-product-hunt-submit",
            "T-9001 Vouch Product Hunt submit",
            "Submit the Vouch listing to Product Hunt and save the live URL. Do not post comments.",
        )
        rows = dl.record_ticket(self.queue, folder, event="create")
        self.assertTrue(rows)
        log = dl.read_log(dl.log_path_for(self.queue))
        self.assertEqual(len(log), 1)
        self.assertEqual(log[0]["ticket_id"], "T-9001")
        self.assertEqual(log[0]["channel"], "Product Hunt")
        self.assertEqual(log[0]["status"], "queued")  # ready/ => queued on create
        self.assertEqual(log[0]["product"], "Vouch")

    def test_complete_updates_status_and_url(self):
        folder = self._write_ticket(
            self.ready / "T-9002-vouch-uneed-submit",
            "T-9002 Vouch Uneed submit",
            "Submit Vouch to the Uneed free queue and record the public URL.",
        )
        dl.record_ticket(self.queue, folder, event="create")
        (folder / "RESULT.md").write_text(
            "STATUS: SUCCESS\n\nListed at https://www.uneed.best/tool/vouch-hacker-news\n",
            encoding="utf-8",
        )
        (folder / "VERIFIED.md").write_text("VERDICT: PASS\nMethod: script\nSeconds: 1\n", encoding="utf-8")
        dl.record_ticket(self.queue, folder, event="complete")
        log = dl.read_log(dl.log_path_for(self.queue))
        self.assertEqual(len(log), 1)
        self.assertEqual(log[0]["status"], "live")
        self.assertIn("uneed.best", log[0]["live_url"])

    def test_non_distribution_ticket_is_not_logged(self):
        folder = self._write_ticket(
            self.ready / "T-9003-safedose-dosing-tests",
            "T-9003 SafeDose dosing tests",
            "Add unit tests for every SafeDose dosing fixture and run pytest. No posting.",
        )
        rows = dl.record_ticket(self.queue, folder, event="create")
        self.assertEqual(rows, [])
        self.assertFalse(dl.log_path_for(self.queue).exists())
        # Completing it must still not create a row.
        (folder / "RESULT.md").write_text("STATUS: SUCCESS\n\nAll fixtures passed.\n", encoding="utf-8")
        rows = dl.record_ticket(self.queue, folder, event="complete")
        self.assertEqual(rows, [])
        self.assertFalse(dl.log_path_for(self.queue).exists())

    def test_blocked_completion_maps_status(self):
        folder = self._write_ticket(
            self.ready / "T-9004-devhunt-date-fix",
            "T-9004 DevHunt date fix",
            "Correct the Vouch DevHunt listing date that still shows 2031.",
        )
        dl.record_ticket(self.queue, folder, event="create")
        (folder / "RESULT.md").write_text("STATUS: BLOCKED\n\nPage still says November 11, 2031.\n", encoding="utf-8")
        dl.record_ticket(self.queue, folder, event="complete")
        log = dl.read_log(dl.log_path_for(self.queue))
        self.assertEqual(log[0]["status"], "blocked")
        self.assertEqual(log[0]["channel"], "DevHunt")


    def test_task_rules_boilerplate_does_not_mark_unrelated_ticket(self):
        folder = self._write_ticket(
            self.ready / "T-9006-send-queue-tool",
            "T-9006 Send queue tool",
            "Write tools/send_queue.py. Send nothing.\n\n"
            "## Rules for every task in this batch\n"
            "- Never: promoting SafeDose or Phantom, Patreon tier changes, YouTube uploads, Reddit posts.\n",
        )
        rows = dl.record_ticket(self.queue, folder, event="create")
        self.assertEqual(rows, [])

    def test_dedupe_same_ticket_channel(self):
        folder = self._write_ticket(
            self.ready / "T-9005-vouch-saashub",
            "T-9005 Vouch SaaSHub",
            "Submit Vouch to SaaSHub and recheck the public page.",
        )
        dl.record_ticket(self.queue, folder, event="create")
        dl.record_ticket(self.queue, folder, event="create")
        log = dl.read_log(dl.log_path_for(self.queue))
        self.assertEqual(len(log), 1)


if __name__ == "__main__":
    unittest.main()
