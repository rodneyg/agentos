#!/usr/bin/env python3
"""Guard tests for PM-044, 046, 050, 051, 056, 057 (Nov 25 2026)."""
from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch
from io import BytesIO

from _rt import Base, run

import apply_form_gate
import apply_stager as stager
import ats_board_sweep as ats
import demand_log
import econ_supply
import source_coverage as sc


class AshbyUnavailableIndexed(unittest.TestCase):
    def test_unavailable_board_excludes_indexed_urls_from_live_count(self):
        def opener(_url):
            return {"status": 404, "data": None, "error": "HTTP 404"}
        board = ats.ash_board("echotwin", opener=opener)
        self.assertFalse(board["ok"])
        indexed = [
            "https://jobs.ashbyhq.com/echotwin/aaa",
            "https://jobs.ashbyhq.com/echotwin/bbb",
        ]
        out = ats.live_openings(board, indexed)
        self.assertEqual(out["count"], 0)
        self.assertEqual(out["verified"], [])
        self.assertEqual(out["unverified_indexed"], indexed)
        self.assertEqual(out["reason"], "ashby-board-unavailable")

    def test_live_board_keeps_only_urls_still_on_the_board(self):
        board = {
            "ok": True,
            "jobs": [{"jobUrl": "https://jobs.ashbyhq.com/echotwin/live"}],
            "reason": "ok",
        }
        out = ats.live_openings(
            board,
            ["https://jobs.ashbyhq.com/echotwin/live", "https://jobs.ashbyhq.com/echotwin/stale"],
        )
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["verified"], ["https://jobs.ashbyhq.com/echotwin/live"])
        self.assertEqual(out["unverified_indexed"], ["https://jobs.ashbyhq.com/echotwin/stale"])


class PostingAgeCannotBeWaived(unittest.TestCase):
    def test_old_listing_is_skipped_even_if_a_brief_says_not_to(self):
        today = dt.date(2026, 11, 25)
        old = stager.posting_age_skip_reason({"posted": "2026-07-01"}, today)  # t1459u: outside three months
        self.assertIn("days old", old)
        fresh = stager.posting_age_skip_reason({"posted": "2026-11-20"}, today)
        self.assertEqual(fresh, "")
        # eligible() applies the same rule
        import apply_guard as ag
        with patch.object(ag, "applied_counts", return_value={}), \
             patch.object(ag, "active_exclusions", return_value={}), \
             patch.object(ag, "jobs_export", return_value=Path("/tmp/no-such-jobs.csv")), \
             patch.object(stager, "used_urls", return_value=(set(), {})), \
             patch.object(stager, "consent_blocked_urls", return_value=set()):
            roles = [
                {"url": "https://hungerrush.breezy.hr/p/old", "company": "HungerRush",
                 "title": "Staff Software Engineer", "location": "US Remote", "posted": "2026-07-01"},
                {"url": "https://example.com/jobs/new", "company": "ExampleCo",
                 "title": "Senior Software Engineer", "location": "US Remote", "posted": "2026-11-20"},
            ]
            out = stager.eligible(roles, Path("/tmp"), Path("/tmp"), today)
            urls = [r["url"] for r in out]
            self.assertNotIn("https://hungerrush.breezy.hr/p/old", urls)
            self.assertIn("https://example.com/jobs/new", urls)


class Http403Recorded(unittest.TestCase):
    def test_fetch_json_records_and_raises_on_403(self):
        with tempfile.TemporaryDirectory() as raw:
            # record_rate_limit writes under source_coverage's queue path from Path(__file__).parents[1]
            # which is the live agent-queue during apply. Use a side-effect-free assertion on the exception
            # and that 403 is treated as HttpBlocked, not as an empty payload.
            def boom(req, timeout=10):
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", hdrs=None, fp=BytesIO(b""))
            with patch("urllib.request.urlopen", side_effect=boom), \
                 patch.object(econ_supply, "_record_http_status") as rec:
                with self.assertRaises(econ_supply.HttpBlocked) as ctx:
                    econ_supply._fetch_json("https://www.welcometothejungle.com/en-GB/companies/revio")
                self.assertEqual(ctx.exception.status, 403)
                rec.assert_called()
                self.assertEqual(rec.call_args.args[-1], 403)


class ManatalBlankRoot(unittest.TestCase):
    def test_http_200_blank_root_is_not_headless_ready(self):
        why = apply_form_gate.form_render_reason("", status=200, url="https://alivio.manatal.com/apply")
        self.assertIn("blank", why)
        html = '<div id="root"></div><script src="/bundle.js"></script>'
        why = apply_form_gate.form_render_reason(html, status=200)
        self.assertIn("blank", why)
        ready = '<form><input name="name"><textarea name="cover"></textarea></form>'
        self.assertEqual(apply_form_gate.form_render_reason(ready, status=200), "")


class DemandLogIdLess(unittest.TestCase):
    def test_idless_legacy_line_does_not_block_add_or_latest(self):
        with tempfile.TemporaryDirectory() as raw:
            q = Path(raw)
            log = q / "demand" / "actions.jsonl"
            log.parent.mkdir()
            log.write_text(
                json.dumps({"action": "legacy", "why": "old", "owner": "x", "target": "y", "channel": "z"}) + "\n",
                encoding="utf-8",
            )
            self.assertEqual(demand_log.latest(q), [])
            row = demand_log.add(
                queue=q, action="draft", why="follow up", owner="COS-77",
                target="lead@example.com", channel="email",
            )
            self.assertTrue(row["id"].startswith("D-"))
            self.assertEqual(len(demand_log.latest(q)), 1)
            # malformed line still on disk
            raw_lines = log.read_text().splitlines()
            self.assertEqual(len(raw_lines), 2)
            self.assertNotIn("id", json.loads(raw_lines[0]))


class LeadUrlClaims(Base):
    def test_concurrent_rounds_cannot_claim_the_same_lead_url(self):
        url = "https://Forums.Example.com/topic/wordpress-lead/"
        first = sc.claim(self.queue, "T-18992", [url], kind="lead")
        self.assertEqual(len(first["claimed"]), 1)
        second = sc.claim(
            self.queue, "T-19032",
            ["https://forums.example.com/topic/wordpress-lead"],
            kind="lead",
        )
        self.assertEqual(second["claimed"], [])
        self.assertEqual(len(second["rejected"]), 1)


if __name__ == "__main__":
    run()
