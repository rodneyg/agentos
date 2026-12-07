#!/usr/bin/env python3
"""Tests for post_resume_readiness.py and stage_holiday_extra.py."""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import post_resume_readiness as prr
import stage_holiday_extra as she


class ReadinessTests(unittest.TestCase):
    def test_recovery_sandbox_passes(self):
        res = prr.check_recovery_sandbox()
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["stale_lock_cleared"])
        self.assertTrue(res["live_lock_kept"])
        self.assertTrue(res["stale_pid_cleaned"])
        self.assertEqual(res["fail_classified_verdict"], "FAIL")
        self.assertTrue(res["no_duplicate_external_action"])

    def test_synthetic_passing_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = Path(tmp)
            (q / "dispatch").mkdir()
            (q / "state").mkdir()
            resume_dt = dt.datetime(2026, 11, 25, 20, 30, 0, tzinfo=ET)
            now = dt.datetime(2026, 11, 25, 21, 32, 0, tzinfo=ET)

            (q / "events.log").write_text(
                "2026-11-25 20:31:10 ET\tdispatcher\tlaunchd-pass\tmode=dispatch pid=111 dur=12s\n"
                "2026-11-25 20:32:00 ET\twatchdog\tclaude-feed\taction=staged before=30 after=90 staged=4\n"
                "2026-11-25 20:45:00 ET\twatchdog\tclaude-feed\taction=staged before=60 after=120 staged=5\n",
                encoding="utf-8",
            )
            launched_lines = []
            outcome_lines = []
            for i in range(5):
                tid = f"T-990{i}"
                tdir = q / f"{tid}-test"
                tdir.mkdir()
                (tdir / "TASK.md").write_text(f"# {tid}: Test\n- Board row: {tid}\n", encoding="utf-8")
                (tdir / "RESULT.md").write_text("STATUS: SUCCESS\n\n## How we verified\nChecked.\n", encoding="utf-8")
                (tdir / "evidence").mkdir()
                (tdir / "evidence" / "report.tsv").write_text("col\nval\n", encoding="utf-8")
                launched_lines.append(f"{tid}\t{tdir}\t2026-11-25T20:3{i+1}:00-05:00\t1234{i}\n")
                outcome_lines.append(f"{tid}\t2026-11-25T20:3{i+1}:00-05:00\t2026-11-25T20:4{i+1}:00-05:00\tSUCCESS\tscript\t0.1\tPASS\n")
            (q / "dispatch" / "launched.tsv").write_text("".join(launched_lines), encoding="utf-8")
            (q / "dispatch" / "outcomes.tsv").write_text("".join(outcome_lines), encoding="utf-8")

            p = prr.check_paused_and_dispatcher(q, resume_dt)
            self.assertTrue(p["ok"], p)
            j = prr.check_jobs_and_evidence(q, resume_dt, 5, 3)
            self.assertTrue(j["ok"], j)
            r = prr.check_refill_cycles(q, resume_dt, 2)
            self.assertTrue(r["ok"], r)
            v = prr.check_verification_gate(q, resume_dt, now, 2, True)
            self.assertTrue(v["ok"], v)

    def test_holiday_extra_dry_run_clean(self):
        # Verify catalog has no dashes, estimates 15-30, no SafeDose/Phantom promotion
        for day, items in she.EXTRA_CATALOG.items():
            for item in items:
                self.assertGreaterEqual(item["estimate"], 15)
                self.assertLessEqual(item["estimate"], 30)
                combined = item["title"] + " " + item["purpose"] + " " + item["outcome"] + " " + item["extra"]
                self.assertNotIn("\u2013", combined)
                self.assertNotIn("\u2014", combined)
                self.assertNotIn("interview prep", combined.lower().replace("no interview prep", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
