#!/usr/bin/env python3
"""Tests for tools/advisor_rec_check.py. Temp queue and temp home only; never touches the real queue.

  python3 tools/test_advisor_rec_check.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import advisor_rec_check as rc  # noqa: E402

NOW = time.mktime(time.strptime("2026-12-05 12:00:00", "%Y-%m-%d %H:%M:%S"))


def at(minutes_ago: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S ET", time.localtime(NOW - minutes_ago * 60))


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.q = self.tmp / "q"
        self.home = self.tmp / "home"
        (self.q / "state" / "advisor").mkdir(parents=True)
        self.home.mkdir()

    def adopt(self, recs):
        (self.q / "state" / "advisor" / "session_state.json").write_text(json.dumps({"adopted": recs}))

    def ticket(self, tid, files):
        d = self.home / (tid + "-advisor-x")
        d.mkdir()
        for name, text in files.items():
            (d / name).write_text(text)
        return d

    def run_check(self, **kw):
        return rc.run(self.q, now=NOW, home=self.home, **kw)

    def status(self, res, i=0):
        return res["rows"][i]["status"]

    def test_no_ticket_fails_after_one_hour(self):
        self.adopt([{"at": at(61), "session": "S", "id": "S1", "ticket": "", "did": ""}])
        res = self.run_check()
        self.assertEqual(self.status(res), "NO_TICKET")
        self.assertFalse(res["ok"])

    def test_no_ticket_inside_window_is_ok(self):
        self.adopt([{"at": at(20), "session": "S", "id": "S1", "ticket": "", "did": ""}])
        res = self.run_check()
        self.assertEqual(self.status(res), "NO_TICKET_YET")
        self.assertTrue(res["ok"])

    def test_ticket_folder_missing_counts_as_no_ticket(self):
        self.adopt([{"at": at(120), "session": "S", "id": "S1", "ticket": "T-9", "did": "D-1"}])
        self.assertEqual(self.status(self.run_check()), "NO_TICKET")

    def test_unstarted_ticket_fails_after_start_sla(self):
        self.ticket("T-1", {"TASK.md": "x"})
        self.adopt([{"at": at(200), "session": "S", "id": "S1", "ticket": "T-1", "did": "D-1"}])
        self.assertEqual(self.status(self.run_check()), "NOT_STARTED")
        self.adopt([{"at": at(100), "session": "S", "id": "S1", "ticket": "T-1", "did": "D-1"}])
        self.assertEqual(self.status(self.run_check()), "TICKETED")

    def test_running_is_ok(self):
        self.ticket("T-1", {"LANE": "claude"})
        self.adopt([{"at": at(30), "session": "S", "id": "S1", "ticket": "T-1", "did": "D-1"}])
        res = self.run_check()
        self.assertEqual(self.status(res), "RUNNING")
        self.assertTrue(res["ok"])

    def test_completed_without_proof_fails(self):
        self.ticket("T-1", {"COMPLETION_STATE": "COMPLETED", "STAGE": "VERIFIED",
                            "PROOF_EVIDENCE.json": json.dumps({"ok": False, "reason": "no PROOF line"})})
        self.adopt([{"at": at(300), "session": "S", "id": "S1", "ticket": "T-1", "did": "D-1"}])
        res = self.run_check()
        self.assertEqual(self.status(res), "DONE_NO_PROOF")
        self.assertIn("no PROOF line", res["rows"][0]["reason"])

    def test_completed_with_proof_passes_and_records_reference(self):
        self.ticket("T-1", {"COMPLETION_STATE": "COMPLETED", "STAGE": "VERIFIED", "RESULT.md": "STATUS: SUCCESS\n\nPROOF: evidence/test.log\n",
                            "PROOF_EVIDENCE.json": json.dumps({"ok": True})})
        self.adopt([{"at": at(300), "session": "S", "id": "S1", "ticket": "T-1", "did": "D-1"}])
        res = self.run_check()
        self.assertEqual(self.status(res), "DONE_PROVEN")
        self.assertEqual(res["rows"][0]["proof"], "evidence/test.log")
        tsv = (self.q / "state" / "advisor" / "rec_proof.tsv").read_text()
        self.assertIn("DONE_PROVEN", tsv)

    def test_merged_pr_delivery_counts_as_proof(self):
        deliv = {"prs": [{"pr": "https://github.com/o/r/pull/1", "evidence": {"pr": {"merged": True}, "functional": {"passed": True}}}]}
        self.ticket("T-1", {"COMPLETION_STATE": "COMPLETED", "STAGE": "VERIFIED", "DELIVERY.json": json.dumps(deliv)})
        self.adopt([{"at": at(300), "session": "S", "id": "S1", "ticket": "T-1", "did": "D-1"}])
        self.assertEqual(self.status(self.run_check()), "DONE_PROVEN")

    def test_retry_pending_is_ok_then_fails_when_idle(self):
        d = self.ticket("T-1", {"COMPLETION_STATE": "COMPLETED", "STAGE": "READY_ATTEMPT_2"})
        self.adopt([{"at": at(500), "session": "S", "id": "S1", "ticket": "T-1", "did": "D-1"}])
        import os
        os.utime(d, (NOW - 600, NOW - 600))
        self.assertEqual(self.status(self.run_check()), "RUNNING")
        os.utime(d, (NOW - 5 * 3600, NOW - 5 * 3600))
        self.assertEqual(self.status(self.run_check()), "NOT_STARTED")

    def test_alert_raised_then_cleared(self):
        self.adopt([{"at": at(90), "session": "ADV-1", "id": "S1", "ticket": "", "did": ""}])
        res = self.run_check(alert=True)
        flag = self.q / "ALERT-ADVISOR-RECS.flag"
        self.assertEqual(res["alert"], "raised")
        self.assertTrue(flag.exists())
        self.ticket("T-5", {"COMPLETION_STATE": "COMPLETED", "STAGE": "VERIFIED", "PROOF_EVIDENCE.json": json.dumps({"ok": True})})
        self.adopt([{"at": at(90), "session": "ADV-1", "id": "S1", "ticket": "T-5", "did": "D-2"}])
        res = self.run_check(alert=True)
        self.assertEqual(res["alert"], "cleared")
        self.assertFalse(flag.exists())

    def test_cli_exit_codes(self):
        self.adopt([{"at": at(90), "session": "S", "id": "S1", "ticket": "", "did": ""}])
        # main() uses the real clock; a 1990 adoption is long overdue
        self.adopt([{"at": "1990-01-01 00:00:00 ET", "session": "S", "id": "S1", "ticket": "", "did": ""}])
        self.assertEqual(rc.main(["--queue", str(self.q)]), 1)
        self.adopt([])
        self.assertEqual(rc.main(["--queue", str(self.q)]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
