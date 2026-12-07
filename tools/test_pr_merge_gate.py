#!/usr/bin/env python3
"""Regression: the shipping workflow must hold a merge while a required check is pending or failed
(Vouch PR 399 merged 12:01:58Z while run 47517131670 'check' was in progress; it later failed)."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import ship_pr, pr_sweep


def c(name, bucket):
    return {"name": name, "bucket": bucket}


class ShipGate(unittest.TestCase):
    def test_pending_required_holds(self):
        g, bad = ship_pr.merge_gate([c("pr-standard", "pass"), c("check", "pending")], "pr-standard")
        self.assertEqual((g, bad), ("hold", ["check"]))

    def test_failed_blocks(self):
        self.assertEqual(ship_pr.merge_gate([c("pr-standard", "pass"), c("check", "fail")], "pr-standard")[0], "fail")

    def test_required_missing_holds(self):
        self.assertEqual(ship_pr.merge_gate([c("check", "pass")], "pr-standard")[0], "hold")

    def test_all_pass_permits(self):
        self.assertEqual(ship_pr.merge_gate([c("pr-standard", "pass"), c("check", "pass"), c("x", "skipping")], "pr-standard")[0], "pass")

    def test_no_checks_holds(self):
        self.assertEqual(ship_pr.merge_gate([], "pr-standard")[0], "hold")


def pr(*roll):
    return {"number": 399, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "statusCheckRollup": list(roll)}


OK = {"status": "COMPLETED", "conclusion": "SUCCESS"}


class SweepGate(unittest.TestCase):
    def test_pending_waits(self):
        self.assertEqual(pr_sweep.classify_lifecycle(pr(OK, {"status": "IN_PROGRESS", "conclusion": ""}), "rodneyg/vouch"), "wait-checks")

    def test_failed_queue_fix(self):
        self.assertEqual(pr_sweep.classify_lifecycle(pr(OK, {"status": "COMPLETED", "conclusion": "FAILURE"}), "rodneyg/vouch"), "queue-fix")

    def test_all_pass_merges(self):
        self.assertEqual(pr_sweep.classify_lifecycle(pr(OK, OK), "rodneyg/vouch"), "merge")


if __name__ == "__main__":
    unittest.main()
