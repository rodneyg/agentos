#!/usr/bin/env python3
"""Regression (R2, Nov 23 2026): the Jobs export that apply_guard/build_batch dedupe against was 2 days stale
(Nov 21 14:11) because refresh_jobs_export.py needed a token nobody supplied. apply_stager now refreshes it
through the agent-parallel profile (existing Google sign-in) when it is over 4 h old, at most hourly."""
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path.home() / "agent-queue" / "tools"))
import apply_stager as a  # noqa: E402


class JobsExportRefresh(unittest.TestCase):
    def test_stale_spawns_once_fresh_skips(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "verify").mkdir()
            f = q / "verify" / "jobs-all-20261121-141144-1.csv"
            f.write_text("Company,Role,URL,Status\n")
            now = dt.datetime.now().astimezone()
            old = now.timestamp() - 2 * 86400
            os.utime(f, (old, old))
            calls = []
            spawn = lambda *x, **k: calls.append(x)
            self.assertEqual(a.maybe_refresh_jobs_export(q, now, spawn=spawn), "refresh spawned")
            self.assertEqual(a.maybe_refresh_jobs_export(q, now, spawn=spawn), "refresh recently attempted")
            self.assertEqual(len(calls), 1)
            self.assertTrue(str(calls[0][0][-1]).endswith("refresh_jobs_export_profile.sh"))
            os.utime(f, (now.timestamp(), now.timestamp()))
            self.assertEqual(a.maybe_refresh_jobs_export(q, now, spawn=spawn), "fresh")

    def test_payload_shape_matches_refresh_parser(self):
        import refresh_jobs_export as r
        hdr = ["Company", "Role", "URL", "Status", "Date", "Notes", "Resume", "Resume changes", "Cover letter", "Stage",
               "Last update", "Next step / owner / deadline", "Applied date", "Is application", "Confirmation"]
        payload = {"range": "Jobs!A1:O2", "majorDimension": "ROWS", "values": [hdr, ["Co", "Eng", "https://x", "Applied"]]}
        self.assertEqual(r.jobs_rows(payload)[0][:3], ["Co", "Eng", "https://x"])


if __name__ == "__main__":
    unittest.main()
