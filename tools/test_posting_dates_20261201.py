#!/usr/bin/env python3
"""Offline fixture tests for posting-date extraction (Ashby publishedAt, Greenhouse first_published, Lever createdAt)."""
import json, os, sys, unittest
from datetime import datetime, timezone
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ats_board_sweep as sw
import apply_guard as ag

FIX = os.environ.get("POSTING_DATE_FIXTURES") or os.path.join(os.getcwd(), "fixtures")
def load(n):
    return json.load(open(os.path.join(FIX, n)))

class Dates(unittest.TestCase):
    def test_ashby_publishedAt(self):
        j = load("ashby.json")["jobs"]
        self.assertEqual(sw.posting_date("ashby", j[0]), ("2026-12-01T15:00:00Z", "ashby publishedAt"))
        self.assertEqual(sw.posting_date("ashby", j[1]), ("", ""))
    def test_greenhouse_first_published_and_fallback(self):
        j = load("gh.json")["jobs"]
        self.assertEqual(sw.posting_date("gh", j[0]), ("2026-11-30T15:00:00Z", "greenhouse first_published"))
        iso, src = sw.posting_date("gh", j[1])
        self.assertEqual(iso, "2026-12-01T14:00:00Z"); self.assertIn("fallback", src)
    def test_lever_createdAt_ms(self):
        j = load("lever.json")[0]
        iso, src = sw.posting_date("lever", j)
        self.assertEqual(src, "lever createdAt")
        self.assertEqual(iso, datetime.fromtimestamp(1795000000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    def test_bad_values(self):
        for v in (None, "", True, "garbage", 12):
            self.assertEqual(sw.posting_date("ashby", {"publishedAt": v}), ("", ""))
    def test_apply_guard_reads_ashby_publishedAt(self):
        now = datetime(2026, 12, 2, 12, 0, tzinfo=ag.ET)
        payload = json.dumps({"publishedAt": "2026-12-01T15:00:00.000+00:00"})
        d, src, raw, kind = ag.extract_posting_dates(payload, "https://jobs.ashbyhq.com/x/1")
        self.assertIsNotNone(d); self.assertEqual(src, "ashby publishedAt"); self.assertEqual(kind, "primary")
        self.assertTrue(ag.posting_age_gate(payload, now=now, url="https://jobs.ashbyhq.com/x/1")["ok"])
        old = json.dumps({"publishedAt": "2026-01-01T00:00:00.000+00:00"})
        self.assertFalse(ag.posting_age_gate(old, now=now, url="https://jobs.ashbyhq.com/x/1", max_age_days=3)["ok"])
    def test_sweep_tuples(self):
        orig = sw.get
        try:
            sw.get = lambda url: load("ashby.json")
            r = sw.ash_dated("x"); self.assertEqual(len(r[0]), 7); self.assertEqual(r[0][5], "2026-12-01T15:00:00Z")
            self.assertEqual(len(sw.ash("x")[0]), 5)
        finally:
            sw.get = orig

if __name__ == "__main__":
    unittest.main(verbosity=2)
