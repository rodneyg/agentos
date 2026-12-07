#!/usr/bin/env python3
"""Regression: a skip code such as SKIP-PAY/DEGREE/ONSITE is not an interview flag (ALERT ECON-DATA, Company-24)."""
from __future__ import annotations

import csv
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import econ_refresh as er  # noqa: E402
import funnels as fn  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))
NOW = dt.datetime(2026, 12, 2, 19, 0, tzinfo=ET)
COLS = ["Company", "Role", "URL", "Status", "Date", "Stage", "Last update", "Next step / owner / deadline",
        "Applied date", "Is application", "Confirmation", "Recruiter reply", "Interview process"]


def _queue(rows: list[dict]) -> Path:
    q = Path(tempfile.mkdtemp())
    inp = q / "funnels" / "inputs"
    inp.mkdir(parents=True)
    with (inp / "jobs.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in COLS})
    (inp / "gmail_threads_detail.json").write_text(json.dumps(
        {"as_of": NOW.isoformat(), "complete": True, "threads": []}), encoding="utf-8")
    return q


class SkipOnsiteIsNotInterview(unittest.TestCase):
    def test_interview_blob_drops_skip_status(self):
        self.assertEqual(fn.interview_blob("SKIP-PAY/DEGREE/ONSITE", "Not submitted"), "Not submitted")
        self.assertIn("onsite", fn.interview_blob("Onsite scheduled", "").lower())

    def test_company_24_skip_row_not_flagged(self):
        q = _queue([{"Company": "Company-24", "URL": "https://e.example/1", "Status": "SKIP-PAY/DEGREE/ONSITE",
                     "Stage": "Not submitted", "Date": "2026-11-28"}])
        a = er.stage_audit(q, NOW)
        self.assertTrue(a["checked"])
        self.assertEqual(a["interview_flags"], 0)
        self.assertEqual(a["unsupported"], [])

    def test_real_unsupported_interview_still_flagged(self):
        q = _queue([{"Company": "Acme", "URL": "https://a.example/1", "Status": "Applied",
                     "Stage": "Onsite interview", "Date": "2026-11-28"}])
        a = er.stage_audit(q, NOW)
        self.assertEqual([u["company"] for u in a["unsupported"]], ["Acme"])

    def test_explicit_interview_true_on_skip_row_still_flagged(self):
        q = _queue([{"Company": "Beta", "URL": "https://b.example/1", "Status": "SKIP-PAY",
                     "Stage": "", "Interview process": "TRUE", "Date": "2026-11-28"}])
        self.assertEqual(er.stage_audit(q, NOW)["interview_flags"], 1)


if __name__ == "__main__":
    unittest.main()
