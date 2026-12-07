"""Incident: Nov 26 2026 (t1553u overnight readiness).
vouch main went red (Check Vouch failed at 468eaaf930, duplicate unpackedInstall). PR #200 and #201
both fix it and were green, but pr_sweep held them as default-branch-red because neither branch was
named by an open fix-red-main ticket. Main stayed red, #202 stayed red, and new fix-red-main tickets
kept opening duplicate PRs.
Fix: pr_sweep._pr_repairs_main allows the merge when the PR's own checks for every failing main
workflow passed after the main failure. PRs without a passing run of that workflow stay held.
"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from _rt import run, TOOLS

spec = importlib.util.spec_from_file_location("pr_sweep_t1553u", TOOLS / "pr_sweep.py")
ps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ps)

REPO = "rodneyg/vouch"
SHA = "468eaaf930aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
MAIN_FAIL = {"databaseId": 7, "workflowName": "Check Vouch", "event": "push", "status": "completed",
             "conclusion": "failure", "headSha": SHA, "headBranch": "main",
             "createdAt": "2026-11-27T00:49:07Z", "url": "https://github.com/rodneyg/vouch/actions/runs/7"}


def pr(rollup):
    return {"number": 200, "title": "fix", "body": "", "isDraft": False, "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN", "statusCheckRollup": rollup, "changedFiles": 1,
            "url": "https://github.com/rodneyg/vouch/pull/200", "headRefName": "fix/duplicate-unpacked-install",
            "headRefOid": "1" * 40}


class Runner:
    def __init__(self, p):
        self.p, self.calls = p, []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ["search", "prs"]:
            return 0, json.dumps([{"repository": {"nameWithOwner": REPO}, "number": 200}]), ""
        if args[:2] == ["repo", "view"]:
            return 0, json.dumps({"defaultBranchRef": {"name": "main"}}), ""
        if args[:2] == ["run", "list"]:
            return 0, json.dumps([MAIN_FAIL]), ""
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps(self.p), ""
        if args[:2] == ["pr", "merge"]:
            return 0, "merged", ""
        return 1, "", "unexpected"


class RedMainRepair(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name) / "agent-queue"
        (self.q / "ready").mkdir(parents=True)
        (self.q / "dispatch").mkdir()
        (self.q / "tools").mkdir()
        for name in ("task_ids.py", "stage_lint.py", "pr_body_check.py"):
            (self.q / "tools" / name).write_bytes((TOOLS / name).read_bytes())
        # an open fix ticket for this sha already exists, so no new ticket is staged
        t = self.q / "ready" / "T-1-fix-red-main-vouch-468eaaf930"
        t.mkdir()
        (t / "REPO").write_text(REPO + "\n")
        (t / "TASK.md").write_text(f"# fix\nDefault branch head: {SHA}\nFix branch: T-1-fix-red-main-vouch-468eaaf930\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_green_run_of_failing_workflow_merges(self):
        r = Runner(pr([{"__typename": "CheckRun", "name": "check", "workflowName": "Check Vouch",
                        "status": "COMPLETED", "conclusion": "SUCCESS", "completedAt": "2026-11-27T01:14:31Z"}]))
        res = ps.sweep(self.q, runner=r)
        self.assertEqual(res["merged"], [f"{REPO}#200"])
        self.assertEqual(res["queued_fixes"], [])

    def test_unrelated_green_pr_still_held(self):
        r = Runner(pr([{"__typename": "CheckRun", "name": "lint", "workflowName": "Lint",
                        "status": "COMPLETED", "conclusion": "SUCCESS", "completedAt": "2026-11-27T01:14:31Z"}]))
        res = ps.sweep(self.q, runner=r)
        self.assertEqual(res["merged"], [])
        self.assertIn(f"{REPO}#200:default-branch-red", res["waiting"])
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in r.calls))

    def test_pass_older_than_main_failure_still_held(self):
        r = Runner(pr([{"__typename": "CheckRun", "name": "check", "workflowName": "Check Vouch",
                        "status": "COMPLETED", "conclusion": "SUCCESS", "completedAt": "2026-11-27T00:10:00Z"}]))
        res = ps.sweep(self.q, runner=r)
        self.assertEqual(res["merged"], [])


if __name__ == "__main__":
    run()
