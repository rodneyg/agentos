#!/usr/bin/python3
"""Tests for odds_loop, assumption_audit, and the morning economic brief."""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import odds_loop as ol  # noqa: E402
import assumption_audit as aa  # noqa: E402
import odds_morning as om  # noqa: E402
import test_opportunity_cohorts as toc  # noqa: E402

ET = toc.ET
NOW = toc.NOW
AFTER = dt.datetime(2026, 11, 22, 5, 10, tzinfo=ET)


class Guards(unittest.TestCase):
    def test_skips_before_first_run_and_during_endurance(self):
        ok, reason = ol.allowed_to_run(dt.datetime(2026, 11, 21, 10, 30, tzinfo=ET))
        self.assertFalse(ok)
        self.assertIn("first run", reason)
        ok, reason = ol.allowed_to_run(dt.datetime(2026, 11, 22, 23, 0, tzinfo=ET), force=False)
        self.assertFalse(ok)
        self.assertIn("endurance", reason)
        ok, reason = ol.allowed_to_run(AFTER)
        self.assertTrue(ok)

    def test_force_runs_and_does_not_stage_applies(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            toc._jobs(q, [{"Company": "A", "Role": "iOS", "Is application": "TRUE",
                           "Applied date": "2026-11-20", "Status": "Submitted"}])
            queued = []
            out = ol.run(q, NOW, enqueue=lambda queue, o: queued.append(o), write=True)
            keys = [o.get("key") for o in queued]
            self.assertIn("proof-sheet:opportunity-cohorts", keys)
            self.assertIn("proof-sheet:odds-ledger", keys)
            self.assertTrue((q / "funnels" / "odds-weights.json").is_file())
            weights = json.loads((q / "funnels" / "odds-weights.json").read_text())
            self.assertEqual(weights["apply_behavior"], "unchanged")
            # No apply tickets appear in leverage as something to stage
            for item in out["leverage"]:
                self.assertNotIn("Screen-lane apply", item.get("title") or "")
            # Morning brief is concise and does not invent cash
            brief = om.format_brief(q)
            self.assertIn("Cash received", brief)
            self.assertIn("1. What happened", brief)
            self.assertNotIn("odds increased", brief.lower())
            self.assertLess(len(brief.splitlines()), 28)
        self.assertIn("Attempts", brief)
        self.assertIn("Bottleneck", brief)
        self.assertIn("assumed", brief.lower())

    def test_assumption_audit_flags_exhaustion_myth(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            toc._jobs(q, [{"Company": "A", "Role": "iOS", "Is application": "TRUE",
                           "Applied date": "2026-11-20", "Status": "Submitted"}])
            (q / "handoffs").mkdir(parents=True)
            (q / "handoffs" / "screen-apply-backlog-1120-preflighted.tsv").write_text(
                "company\trole\nBlueCargo\tAI Engineer\nFetch\tiOS\n", encoding="utf-8"
            )
            flags = {f["assumption"]: f for f in aa.assumptions(q, NOW)}
            self.assertEqual(flags[[k for k in flags if "exhausted" in k][0]]["verdict"], "contradicted")
            self.assertEqual(flags[[k for k in flags if "stop or narrow" in k][0]]["verdict"], "rejected_by_standing_rule")


if __name__ == "__main__":
    unittest.main()
