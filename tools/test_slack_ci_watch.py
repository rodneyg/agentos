#!/usr/bin/env python3
"""Tests for tools/slack_ci_watch.py."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slack_ci_watch as watch
import slack_rate

import datetime as dt
try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/Detroit")
except Exception:
    _ET = dt.timezone(dt.timedelta(hours=-5))

def _slot(hour, day=26, month=11, year=2026):
    return dt.datetime(year, month, day, hour, 0, tzinfo=_ET)


def _runner_from_map(mapping):
    """mapping is a list of (predicate, returncode, stdout). First match wins."""

    def runner(args, timeout=60):
        joined = " ".join(str(a) for a in args)
        for pred, code, out in mapping:
            if pred(args, joined):
                return code, out, ""
        return 1, "", "unexpected: " + joined

    return runner


def _is_pr_list(args, joined, repo):
    return args[:3] == ["gh", "pr", "list"] and repo in joined


def _is_run_list(args, joined, repo, branch):
    return args[:3] == ["gh", "run", "list"] and repo in joined and branch in joined


def _is_vercel(args, joined, project):
    return args[:2] == ["vercel", "ls"] and project in args


def _is_gh_deploy(args, joined, repo, statuses=False):
    if not (args[:2] == ["gh", "api"] and repo in joined and "deployments" in joined):
        return False
    return ("/statuses" in joined) if statuses else ("/statuses" not in joined)


RUN_MAIN = {
    "databaseId": 111,
    "headBranch": "main",
    "conclusion": "success",
    "status": "completed",
    "url": "https://github.com/rodneyg/SafeDose/actions/runs/111",
    "event": "push",
    "name": "ios-ci",
    "number": 10,
}
RUN_PR = {
    "databaseId": 222,
    "headBranch": "feat/x",
    "conclusion": "failure",
    "status": "completed",
    "url": "https://github.com/rodneyg/SafeDose/actions/runs/222",
    "event": "pull_request",
    "name": "ios-ci",
    "number": 11,
}
PR = {"number": 678, "headRefName": "feat/x", "url": "https://github.com/rodneyg/SafeDose/pull/678"}
VERCEL = {
    "deployments": [
        {
            "createdAt": 1,
            "name": "safe-dose",
            "state": "READY",
            "url": "safe-dose-abc.vercel.app",
            "meta": {
                "githubOrg": "rodneyg",
                "githubRepo": "SafeDose",
                "githubCommitRef": "feat/x",
                "githubPrId": "678",
                "githubCommitAuthorEmail": "owner@example.com",
            },
        }
    ]
}


def _base_map():
    empty_prs = json.dumps([])
    empty_runs = json.dumps([])
    empty_dep = json.dumps([])
    return [
        (lambda a, j: _is_pr_list(a, j, "rodneyg/SafeDose"), 0, json.dumps([PR])),
        (lambda a, j: _is_run_list(a, j, "rodneyg/SafeDose", "main"), 0, json.dumps([RUN_MAIN])),
        (lambda a, j: _is_run_list(a, j, "rodneyg/SafeDose", "feat/x"), 0, json.dumps([RUN_PR])),
        (lambda a, j: _is_vercel(a, j, "safe-dose"), 0, json.dumps(VERCEL)),
        (lambda a, j: _is_pr_list(a, j, "rodneyg/Vouch"), 0, empty_prs),
        (lambda a, j: _is_run_list(a, j, "rodneyg/Vouch", "main"), 0, empty_runs),
        (lambda a, j: _is_vercel(a, j, "vouch"), 0, json.dumps({"deployments": []})),
        (lambda a, j: _is_pr_list(a, j, "rodneyg/Phantom"), 0, empty_prs),
        (lambda a, j: _is_run_list(a, j, "rodneyg/Phantom", "main"), 0, empty_runs),
        (lambda a, j: _is_gh_deploy(a, j, "rodneyg/Phantom", False), 0, empty_dep),
    ]


class CiWatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name)
        (self.queue / "state").mkdir()
        self.runner = _runner_from_map(_base_map())

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_run_seeds_silently(self):
        with mock.patch("slack_ci_watch.slack_post.post") as posted:
            result = watch.run(self.queue, runner=self.runner)
        posted.assert_not_called()
        self.assertEqual(result["sent"], 0)
        state = watch.load_state(watch.state_path(self.queue))
        self.assertTrue(state["seeded"])
        self.assertIn("run:rodneyg/SafeDose:111", state["ids"])
        self.assertIn("run:rodneyg/SafeDose:222", state["ids"])
        self.assertIn("vercel:safe-dose-abc.vercel.app", state["ids"])
        self.assertTrue(any("Phantom" in g for g in state.get("gaps") or result.get("gaps") or []))

    def test_restart_does_not_repost(self):
        watch.run(self.queue, runner=self.runner)
        with mock.patch("slack_ci_watch.slack_post.post") as posted:
            result = watch.run(self.queue, runner=self.runner)
        posted.assert_not_called()
        self.assertEqual(result["sent"], 0)

    def test_posts_new_completed_run_once(self):
        watch.run(self.queue, runner=self.runner)
        new_run = dict(RUN_MAIN)
        new_run["databaseId"] = 333
        new_run["conclusion"] = "failure"
        new_run["url"] = "https://github.com/rodneyg/SafeDose/actions/runs/333"
        mapping = _base_map()
        # Replace main branch runs with old + new.
        mapping[1] = (
            lambda a, j: _is_run_list(a, j, "rodneyg/SafeDose", "main"),
            0,
            json.dumps([RUN_MAIN, new_run]),
        )
        runner = _runner_from_map(mapping)
        # Midday: hold for the evening digest.
        with mock.patch("slack_ci_watch.slack_post.post", return_value=200) as posted:
            held = watch.run(self.queue, runner=runner, now=_slot(7))
        self.assertEqual(held["sent"], 0)
        posted.assert_not_called()
        # Evening slot: one compact digest, then nothing more the same evening.
        with mock.patch("slack_ci_watch.slack_post.post", return_value=200) as posted:
            result = watch.run(self.queue, runner=runner, now=_slot(18))
        self.assertEqual(result["sent"], 1)
        channel, text = posted.call_args[0]
        self.assertEqual(channel, "ci-and-prs")
        self.assertIn("*CI and PRs", text)
        self.assertIn(":x: CI fail (1):", text)
        self.assertIn("https://github.com/rodneyg/SafeDose/actions/runs/333", text)
        self.assertIn("SafeDose main", text)
        self.assertNotIn("@gmail.com", text)
        self.assertLessEqual(len(text.splitlines()), 6)

    def test_vercel_fallback_gap_when_cli_fails(self):
        mapping = [
            (lambda a, j: _is_pr_list(a, j, "rodneyg/SafeDose"), 0, json.dumps([])),
            (lambda a, j: _is_run_list(a, j, "rodneyg/SafeDose", "main"), 0, json.dumps([])),
            (lambda a, j: _is_vercel(a, j, "safe-dose"), 1, ""),
            (lambda a, j: _is_gh_deploy(a, j, "rodneyg/SafeDose", False), 0, json.dumps([
                {"id": 99, "environment": "Production", "url": "https://api.github.com/repos/rodneyg/SafeDose/deployments/99"},
            ])),
            (lambda a, j: _is_gh_deploy(a, j, "rodneyg/SafeDose", True), 0, json.dumps([
                {"state": "success", "target_url": "https://safe-dose.vercel.app", "description": "Ready"},
            ])),
            (lambda a, j: _is_pr_list(a, j, "rodneyg/Vouch"), 0, json.dumps([])),
            (lambda a, j: _is_run_list(a, j, "rodneyg/Vouch", "main"), 0, json.dumps([])),
            (lambda a, j: _is_vercel(a, j, "vouch"), 0, json.dumps({"deployments": []})),
            (lambda a, j: _is_pr_list(a, j, "rodneyg/Phantom"), 0, json.dumps([])),
            (lambda a, j: _is_run_list(a, j, "rodneyg/Phantom", "main"), 0, json.dumps([])),
            (lambda a, j: _is_gh_deploy(a, j, "rodneyg/Phantom", False), 0, json.dumps([])),
        ]
        runner = _runner_from_map(mapping)
        result = watch.run(self.queue, runner=runner)
        gaps = " ".join(result.get("gaps") or [])
        self.assertIn("GitHub deployment statuses", gaps)
        state = watch.load_state(watch.state_path(self.queue))
        self.assertIn("ghdeploy:rodneyg/SafeDose:99", state["ids"])

    def test_message_has_pr_and_strips_email_in_sanitize(self):
        items, gaps = watch.collect_all(runner=self.runner)
        texts = [i["text"] for i in items]
        self.assertTrue(any("SafeDose PR #678: CI fail" in t for t in texts))
        self.assertTrue(any("SafeDose PR #678: deploy pass" in t for t in texts))
        self.assertTrue(all("gmail.com" not in t for t in texts))
        self.assertTrue(any(i.get("kind") == "ci" and i.get("number") == 678 and i.get("result") == "fail" for i in items))
        self.assertTrue(any(i.get("kind") == "deploy" and i.get("number") == 678 and i.get("result") == "pass" for i in items))


if __name__ == "__main__":
    unittest.main()
