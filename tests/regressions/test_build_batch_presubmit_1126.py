#!/usr/bin/env python3
"""t1444u: non-Lever Instinct backlog rows pass apply_guard --url before handoff (ZenBusiness regression)."""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import build_batch as bb
import apply_guard as ag

ZEN = {"company": "Zenbusiness", "role": "Senior Software Engineer, Developer Platform & AI Tooling",
       "url": "https://job-boards.greenhouse.io/zenbusiness/jobs/5201646007", "reason": "Codex held; public ATS sweep role for Instinct",
       "source": "instinct-apply-backlog"}


def run(presubmit):
    args = types.SimpleNamespace(max=5, fetch_budget=0)
    with patch.object(bb, "lever_captcha_rows", return_value=[]), \
         patch.object(bb, "screen_backlog_rows", return_value=[dict(ZEN)]), \
         patch.object(bb, "excluded", return_value=None), \
         patch.object(bb, "public_form_policy_reason", return_value=""), \
         patch.object(bb, "prefilter_ctx", return_value={}), \
         patch.object(ag, "CAP", 2), \
         patch.object(bb, "instinct_facts", side_effect=lambda f, **k: f), \
         patch.object(bb.glob, "glob", return_value=[]), \
         patch.object(bb, "presubmit_block", side_effect=presubmit) as gate:
        out, skipped = bb.instinct(args, set(), set(), set(), set())
    return out, skipped, gate


class PresubmitGate(unittest.TestCase):
    def test_blocked_row_not_handed_off(self):
        out, skipped, gate = run(lambda c, r, u: "BLOCK: posting date unknown")
        self.assertEqual(out, [])
        self.assertTrue(any("posting date unknown" in s["reason"] for s in skipped))
        gate.assert_called_once()

    def test_clean_row_still_handed_off(self):
        out, skipped, gate = run(lambda c, r, u: None)
        self.assertEqual([o["company"] for o in out], ["Zenbusiness"])

    def test_gate_fails_closed(self):
        with patch.object(bb.subprocess, "run", side_effect=OSError("boom")):
            self.assertIn("presubmit gate error", bb.presubmit_block("A", "B", "https://x"))


if __name__ == "__main__":
    unittest.main()
