#!/usr/bin/env python3
"""Guard tests for PM-017..022 and the PM-014 superseded-pruning fix (Nov 25 2026)."""
from __future__ import annotations

import time
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from _rt import AQ, Base, run

import apply_stager as astager
import claude_feed
import disk_cleanup
import econ_refresh
import offered_slots as o
import send_queue

ET = ZoneInfo("America/Detroit")


class LeadDiscoveryRotation(unittest.TestCase):
    def test_lead_discovery_rotates_off_exhausted_hn(self):
        themes = " ".join(
            purpose
            for key, _title, purpose in claude_feed.DECLINE_THEMES
            if key == "lead-discovery"
        )
        self.assertTrue(themes)
        self.assertIn("forum job boards", themes.lower())
        self.assertIn("used up", themes.lower())
        # The old exclusive source list must not be the only instruction.
        self.assertNotIn(
            "Find 10 fresh public buyer leads (HN, GitHub, Product Hunt, indie blogs)",
            themes,
        )


class ClaudeDriveTools(unittest.TestCase):
    def test_allowed_tools_include_drive_reads(self):
        text = (AQ / 'claude.sh').read_text()
        for name in (
            "mcp__claude_ai_Google_Drive__search_files",
            "mcp__claude_ai_Google_Drive__read_file_content",
            "mcp__claude_ai_Google_Drive__get_file_permissions",
        ):
            self.assertIn(name, text)


class SiblingOfferBuffer(Base):
    def test_back_to_back_offers_clash(self):
        import datetime as dt

        q = self.queue
        (q / "state").mkdir(exist_ok=True)
        (q / "state" / "calendar-busy.json").write_text('{"fetched_at":"2026-11-25T18:00:00-05:00","busy":[]}')
        now = dt.datetime(2026, 11, 25, 18, 0, tzinfo=ET)
        ok, _ = o.reserve(
            q,
            "Cory O'Daniel",
            "thread-cory",
            "gmail",
            "grok",
            ["2026-12-02 13:00"],
            status="offered",
            now=now,
        )
        self.assertTrue(ok)
        start = dt.datetime(2026, 12, 2, 13, 30, tzinfo=ET)
        end = dt.datetime(2026, 12, 2, 14, 0, tzinfo=ET)
        why = o.clashes(q, "Person-17", start, end, now=now)
        self.assertTrue(why, "1:30 must clash with a 1:00-1:30 offer (10/5 buffer)")
        self.assertTrue(any("Cory" in w for w in why))


class LedgerMessageId(unittest.TestCase):
    def test_thread_prefix_is_not_a_message_id(self):
        self.assertEqual(econ_refresh.ledger_message_id("thread:1a0000000000000c"), "")
        self.assertEqual(econ_refresh.ledger_message_id("thread:abc:2026-11-25 16:00"), "")
        self.assertEqual(econ_refresh.ledger_message_id(""), "")
        self.assertEqual(econ_refresh.ledger_message_id("19abc123def"), "19abc123def")


class RecordSentRequiresTask(unittest.TestCase):
    def test_empty_task_is_rejected_before_ledger_write(self):
        with self.assertRaises(ValueError) as ctx:
            send_queue.cmd_record_sent(
                to="someone@example.com",
                subject="Hello",
                body="Hi",
                message_id="mid-1",
                thread_id="tid-1",
                task="",
                draft_id="",
                sent_at=None,
                skip_check=True,
            )
        self.assertIn("--task", str(ctx.exception))


class WorkplacePreStage(unittest.TestCase):
    def test_in_person_is_skipped_remote_is_kept(self):
        self.assertEqual(
            astager.workplace_skip_reason("San Francisco only, in-person"),
            "in-person/on-site workplace",
        )
        self.assertEqual(astager.workplace_skip_reason("US Remote"), "")
        self.assertEqual(
            astager.workplace_skip_reason("San Francisco (on-site)"),
            "in-person/on-site workplace",
        )
        self.assertEqual(
            astager.workplace_skip_reason("San Francisco or Remote"),
            "",
        )

    def test_consent_urls_are_not_restaged(self):
        import tempfile

        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw)
            (home / "handoffs").mkdir()
            (home / "handoffs" / "form-blockers.tsv").write_text(
                "url\treason\nhttps://jobs.example.com/a\tconsent question after staging\n"
                "https://jobs.example.com/b\trequires mailing address\n",
                encoding="utf-8",
            )
            blocked = astager.consent_blocked_urls(home)
            self.assertIn("https://jobs.example.com/a", blocked)
            self.assertNotIn("https://jobs.example.com/b", blocked)


class SupersededDiskPrune(unittest.TestCase):
    def test_superseded_without_result_is_finished_and_run_is_raw(self):
        ticket = Path("/tmp") / "pm-014-does-not-exist-superseded" / "T-1"
        # result_status does not need the dir to exist when checking parts + missing RESULT
        # Use a path with 'superseded' in it.
        fake = Path("/tmp/x/superseded/T-999-demo")
        self.assertTrue(disk_cleanup.is_superseded(fake))
        self.assertEqual(disk_cleanup.result_status(fake), "SUPERSEDED")
        self.assertIn("SUPERSEDED", disk_cleanup.FINISHED)
        self.assertTrue(disk_cleanup.is_raw_dir(Path("/tmp/attempt-1/run")))

    def test_collect_prunes_superseded_run_tree(self):
        import tempfile

        with tempfile.TemporaryDirectory() as raw:
            queue = Path(raw)
            ticket = queue / "superseded" / "T-1466-dup-idcollision"
            run_dir = ticket / "attempt-1" / "run"
            run_dir.mkdir(parents=True)
            (run_dir / "blob.bin").write_bytes(b"x" * 4096)
            old_queue = disk_cleanup.QUEUE
            try:
                disk_cleanup.QUEUE = queue
                targets = disk_cleanup.collect_task_targets(set(), time.time(), live_paths=set())
            finally:
                disk_cleanup.QUEUE = old_queue
            paths = {p.resolve() for p, _ in targets}
            self.assertIn(run_dir.resolve(), paths)


if __name__ == "__main__":
    run()
