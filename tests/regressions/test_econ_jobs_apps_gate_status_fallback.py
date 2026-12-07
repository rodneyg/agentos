#!/usr/bin/env python3
"""Regression (t1140u part 7, Nov 22 2026): "application rows fell from 381 to 289, refusing to publish".

The reader that saw 289 counted only `Is application` = TRUE. The live Jobs tab (gviz CSV) leaves that cell
blank on many applied rows (455 blank, 289 TRUE, 165 FALSE on Nov 22) while Status says Submitted/Applied.
The publish gate must use the same applied test as the funnel (TRUE/Yes or an applied Status), so it counts
434 and publishes, and it must still refuse a real drop.
"""
import csv
import datetime as dt
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path.home() / "agent-queue" / "tools"))
import econ_refresh as er  # noqa: E402


def sheet(n_true, n_blank_submitted, n_other):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=er.JOBS_COLUMNS)
    w.writeheader()
    i = 0
    for flag, status, k in (("TRUE", "Submitted", n_true), ("", "Submitted", n_blank_submitted), ("FALSE", "Researching", n_other)):
        for _ in range(k):
            i += 1
            w.writerow({"Company": f"Co{i}", "Role": "Eng", "URL": f"https://x/{i}", "Status": status, "Is application": flag})
    return buf.getvalue()


class AppsGate(unittest.TestCase):
    def run_refresh(self, prev_csv, new_csv):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        q = Path(td.name)
        (er.inputs_dir(q) / "jobs.csv").write_text(prev_csv)
        return er.refresh_jobs(q, dt.datetime(2026, 11, 22, 8, 0), fetch=lambda req: {"ok": True, "csv": new_csv})

    def test_blank_flag_with_applied_status_counts(self):
        rows = list(csv.DictReader(io.StringIO(sheet(289, 145, 165))))
        self.assertEqual(er.applied_count(rows), 434)

    def test_publishes_when_only_the_true_flag_count_dropped(self):
        prev = sheet(381, 0, 400)
        ok, detail = self.run_refresh(prev, sheet(289, 145, 420))
        self.assertTrue(ok, detail)
        self.assertNotIn("refusing", detail)

    def test_still_refuses_a_real_drop(self):
        ok, detail = self.run_refresh(sheet(434, 0, 400), sheet(200, 0, 640))
        self.assertFalse(ok)
        self.assertIn("application rows fell from 434 to 200", detail)


if __name__ == "__main__":
    unittest.main()
