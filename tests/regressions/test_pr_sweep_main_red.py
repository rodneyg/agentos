#!/usr/bin/env python3
"""Offline regression coverage for default-branch merge protection."""
import datetime as dt
import os
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).with_name("pr_sweep.py")
if not SOURCE.is_file():
    root = Path(os.environ.get("AQ_ROOT") or Path(__file__).resolve().parents[2])
    SOURCE = root / "tools" / "pr_sweep.py"
spec = importlib.util.spec_from_file_location("pr_sweep_under_test", SOURCE)
pr_sweep = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(pr_sweep)

REPO = "rodneyg/vouch"
SHA = "abcdef0123456789abcdef0123456789abcdef01"
PR = {
    "number": 44,
    "title": "Safe fix",
    "body": "",
    "isDraft": False,
    "mergeable": "MERGEABLE",
    "mergeStateStatus": "CLEAN",
    "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}],
    "changedFiles": 1,
    "url": "https://github.com/rodneyg/vouch/pull/44",
    "headRefName": "feature-branch",
    "headRefOid": "1111111111111111111111111111111111111111",
}


def push_run(conclusion="failure", sha=SHA, name="CI", when="2026-11-26T19:34:00Z"):
    return {
        "databaseId": 7,
        "workflowName": name,
        "event": "push",
        "status": "completed",
        "conclusion": conclusion,
        "headSha": sha,
        "headBranch": "main",
        "createdAt": when,
        "url": "https://github.com/rodneyg/vouch/actions/runs/7",
    }


class FakeRunner:
    def __init__(self, runs=None, read_error=None, pr=None):
        self.runs = runs if runs is not None else [push_run()]
        self.read_error = read_error
        self.pr = dict(PR if pr is None else pr)
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:3] == ["search", "prs", "--owner"]:
            return 0, json.dumps([{"repository": {"nameWithOwner": REPO}, "number": self.pr["number"]}]), ""
        if args[:2] == ["repo", "view"]:
            if self.read_error:
                return 1, "", self.read_error
            return 0, json.dumps({"defaultBranchRef": {"name": "main"}}), ""
        if args[:2] == ["run", "list"]:
            return 0, json.dumps(self.runs), ""
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps(self.pr), ""
        if args[:2] == ["pr", "merge"]:
            return 0, "merged", ""
        return 1, "", "unexpected command: " + " ".join(args)


class DefaultBranchGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.queue = self.home / "agent-queue"
        (self.queue / "ready").mkdir(parents=True)
        (self.queue / "dispatch").mkdir()
        (self.queue / "tools").mkdir()
        for name in ("task_ids.py", "stage_lint.py", "pr_body_check.py"):
            tools_root = Path(os.environ.get("AQ_ROOT") or Path(__file__).resolve().parents[1]) / "tools"
            source = tools_root / name
            (self.queue / "tools" / name).write_bytes(source.read_bytes())

    def tearDown(self):
        self.tmp.cleanup()

    def test_red_main_blocks_merge_and_stages_one_ticket(self):
        runner = FakeRunner()
        result = pr_sweep.sweep(self.queue, runner=runner)
        self.assertEqual(result["merged"], [])
        self.assertEqual(len(result["queued_fixes"]), 1)
        self.assertIn(f"{REPO}#44:default-branch-red", result["waiting"])
        tickets = list((self.queue / "ready").glob("T-*/TASK.md"))
        self.assertEqual(len(tickets), 1)
        task_text = tickets[0].read_text()
        self.assertIn(f"Default branch head: {SHA}", task_text)
        self.assertRegex(task_text, r"(?m)^Fix branch: T-\d+-fix-red-main-vouch-[0-9a-f]{10}$")
        self.assertIn("run list", " ".join(" ".join(x) for x in runner.calls))

    def test_second_sweep_does_not_stage_another_ticket(self):
        runner = FakeRunner()
        pr_sweep.sweep(self.queue, runner=runner)
        result = pr_sweep.sweep(self.queue, runner=runner)
        self.assertEqual(result["queued_fixes"], [])
        self.assertEqual(len(list((self.queue / "ready").glob("T-*/TASK.md"))), 1)

    def test_green_main_merges_as_before(self):
        runner = FakeRunner(runs=[push_run("success")])
        result = pr_sweep.sweep(self.queue, runner=runner)
        self.assertEqual(result["merged"], [f"{REPO}#44"])
        self.assertTrue(any(c[:2] == ["pr", "merge"] for c in runner.calls))
        self.assertEqual(result["queued_fixes"], [])

    def test_fix_ticket_branch_can_merge_while_main_is_red(self):
        ticket = self.queue / "ready" / "T-123-fix-main"
        ticket.mkdir()
        (ticket / "REPO").write_text(REPO + "\n")
        (ticket / "BRANCH").write_text("feature-branch\n")
        (ticket / "TASK.md").write_text(f"# fix\nDefault branch head: {SHA}\n")
        runner = FakeRunner()
        result = pr_sweep.sweep(self.queue, runner=runner)
        self.assertEqual(result["merged"], [f"{REPO}#44"])
        self.assertTrue(any(c[:2] == ["pr", "merge"] for c in runner.calls))

    def test_read_error_records_error_and_stages_nothing(self):
        runner = FakeRunner(read_error="permission denied")
        result = pr_sweep.sweep(self.queue, runner=runner)
        self.assertEqual(result["queued_fixes"], [])
        self.assertEqual(result["merged"], [])
        self.assertTrue(any("default-branch-read-failed" in e for e in result["errors"]))
        self.assertEqual(list((self.queue / "ready").glob("T-*/TASK.md")), [])
        self.assertFalse(any(c[:2] == ["run", "list"] for c in runner.calls))

    def test_ignored_and_newer_workflow_runs_do_not_false_flag(self):
        runs = [
            push_run("failure", name="CI", when="2026-11-26T19:34:00Z"),
            push_run("success", name="CI", when="2026-11-26T19:40:00Z"),
            push_run("failure", name="Deploy", when="2026-11-26T19:41:00Z"),
            push_run("failure", name="Changelog publish", when="2026-11-26T19:42:00Z"),
            push_run("failure", name="Scheduled cleanup", when="2026-11-26T19:43:00Z"),
        ]
        runner = FakeRunner(runs=runs)
        result = pr_sweep.sweep(self.queue, runner=runner)
        self.assertEqual(result["merged"], [f"{REPO}#44"])
        self.assertEqual(result["queued_fixes"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
