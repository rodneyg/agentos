"""t1553u (Nov 26 2026): 7:30 AM ET morning report must include Do What You Want pass/fail evidence.

ChatGPT's final overnight instruction asked the existing morning report to include: whether Do What You
Want passed real end-to-end screen control, with screenshot and verification evidence; its actual PR and
repository status; verified work grouped by goal; failures resolved without a human; remaining blockers
and next eligible work; and a clear split between completed work and attempts, drafts, queued tasks, or
unverified claims. facts() must pick up evidence/morning-report-dwyw.md, and both the Codex prompt and
the deterministic fallback must include that block.
"""
from __future__ import annotations

import os
import time
import unittest
from pathlib import Path

from _rt import AQ, Base, run

import morning_report as mr


class MorningReportDwyw(Base):
    def test_format_requires_dwyw_block(self):
        text = mr.FORMAT
        self.assertIn("Do What You Want", text)
        self.assertIn("morning-report-dwyw.md", text)
        self.assertIn("end-to-end screen-control", text)
        self.assertIn("PR and repository status", text)
        self.assertIn("ATTEMPT", text)
        self.assertIn("UNVERIFIED", text)

    def test_fallback_includes_dwyw_brief_and_status(self):
        fx = {
            "finished": [{"task": "T-1-other", "evidence": [{"links": ["https://example.com/pr/2"]}]}],
            "dwyw": {"tasks": [{
                "task": "T-99484123229958600-dwyw-chatgpt-final-instruction-1126",
                "status": "BLOCKED",
                "brief": "Screen control: FAIL. PR #1 MERGED. Evidence: evidence/prior-textedit-attempt.png",
                "screenshots": ["evidence/prior-textedit-attempt.png"],
            }]},
        }
        txt = mr.fallback(fx)
        self.assertIn("Do What You Want screen control:", txt)
        self.assertIn("BLOCKED", txt)
        self.assertIn("PR #1 MERGED", txt)
        self.assertIn("prior-textedit-attempt.png", txt)

    def test_fallback_notes_missing_dwyw_evidence(self):
        txt = mr.fallback({"finished": [], "dwyw": {"tasks": []}})
        self.assertIn("Do What You Want screen control:", txt)
        self.assertIn("no evidence/morning-report-dwyw.md", txt)

    def test_dwyw_facts_reads_brief_from_task_folder(self):
        q = Path(self.root) / "agent-queue"
        d = q.parent / "T-99484123229958600-dwyw-chatgpt-final-instruction-1126"
        (d / "evidence").mkdir(parents=True)
        (q / "completed").mkdir(parents=True)
        (d / "RESULT.md").write_text("STATUS: BLOCKED\n\nScreen test not run.\n")
        (d / "evidence" / "morning-report-dwyw.md").write_text(
            "Screen control: FAIL. PR #1 already MERGED at https://github.com/rodneyg/do-what-you-want/pull/1\n"
        )
        (d / "evidence" / "shot.png").write_bytes(b"png")
        prev = mr.Q
        try:
            mr.Q = q
            fx = mr.dwyw_facts(time.time() - 3600)
        finally:
            mr.Q = prev
        self.assertTrue(fx["tasks"], fx)
        rec = fx["tasks"][0]
        self.assertEqual(rec["status"], "BLOCKED")
        self.assertIn("PR #1 already MERGED", rec["brief"])
        self.assertTrue(any(str(p).endswith("shot.png") for p in rec.get("screenshots") or []))

    def test_morning_report_post_still_scheduled_730(self):
        # The live LaunchAgent is machine-local. The repo ships a sanitized template.
        root = Path(AQ)
        matches = list(root.glob("launchd/*morning-report-post*.plist.template"))
        self.assertTrue(matches, "missing morning-report-post launchd template")
        text = matches[0].read_text()
        self.assertIn("<key>Hour</key><integer>7</integer>", text)
        self.assertIn("<key>Minute</key><integer>30</integer>", text)
        self.assertIn("morning_report.py", text)
        self.assertIn("<string>post</string>", text)


if __name__ == "__main__":
    run()
