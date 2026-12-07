"""t1265 false-success PR fix (T-15162 / T-15164, Nov 24 2026).

A 0.5 s VERIFY.sh marked two Safe PR tickets SUCCESS/PASS right after the PR opened while ios-ci on the
head SHA was red (PR #17) or still running (PR #16). Rule: a PR-producing ticket is SUCCESS only after CI
is green on the head SHA; otherwise PR_OPEN_UNVERIFIED (not a failure, never relaunched, rechecked).
Offline: gh is faked, no network."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _rt  # noqa: E402,F401  (sandbox guards)
import attempts  # noqa: E402
import delivery_outcomes as do  # noqa: E402
import verify_gate as vg  # noqa: E402

PR = "https://github.com/rodneyg/Safe/pull/17"
SHA = "61104ea0000000000000000000000000000000aa"


def fake_gh(runs, statuses=()):
    def gh(path):
        if path.endswith("/check-runs?per_page=100"):
            assert SHA in path, path
            return {"check_runs": list(runs)}
        if path.endswith("/status"):
            return {"statuses": list(statuses)}
        raise AssertionError(path)
    return gh


def run(name, status="completed", conclusion="success"):
    return {"name": name, "status": status, "conclusion": conclusion, "html_url": f"https://github.com/x/runs/{name}"}


def make_task(root, ci_state, merged=False, slug="safe-ios-wp1c-deps-cocoapods-spm"):
    d = Path(root) / f"T-15162-{slug}"
    d.mkdir(parents=True)
    (d / "TASK.md").write_text("# T-15162\nOpen a PR for the iOS dependency upgrade.\n")
    (d / "RESULT.md").write_text(f"STATUS: SUCCESS\nOne open draft PR.\n\n- [Safe PR #17]({PR})\n")
    ev = {"pr": {"url": PR, "merged": merged, "merge_sha": "", "base": "master", "default_branch": "master"},
          "files": ["Podfile", "Podfile.lock", ".github/workflows/ios-ci.yml"], "category": "native"}
    if ci_state is not None:
        ev["head_ci"] = {"sha": SHA, "state": ci_state, "detail": f"head {SHA[:7]}: {ci_state}"}
    (d / "DELIVERY.json").write_text(json.dumps({"collected_by": "delivery_outcomes.audit", "prs": [{"pr": PR, "evidence": ev}]}))
    return d


class HeadCiState(unittest.TestCase):
    def test_states(self):
        self.assertEqual(do.head_ci_state("o/r", SHA, gh_json=fake_gh([run("build", "in_progress", None)]))["state"], "pending")
        self.assertEqual(do.head_ci_state("o/r", SHA, gh_json=fake_gh([run("build", conclusion="failure")]))["state"], "red")
        self.assertEqual(do.head_ci_state("o/r", SHA, gh_json=fake_gh([run("build"), run("lint", conclusion="skipped")]))["state"], "green")
        self.assertEqual(do.head_ci_state("o/r", SHA, gh_json=fake_gh([]))["state"], "none")
        self.assertEqual(do.head_ci_state("o/r", SHA, gh_json=fake_gh([run("build")], [{"context": "ci/x", "state": "pending"}]))["state"], "pending")
        self.assertEqual(do.head_ci_state("o/r", SHA, gh_json=fake_gh([run("build")], [{"context": "ci/x", "state": "error"}]))["state"], "red")


class PrGate(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="aq-prci-")

    def test_replay_t15162_script_pass_red_ci_is_not_success(self):
        for i, ci in enumerate(("red", "pending", "none", None)):
            d = make_task(Path(self.root) / f"case{i}", ci)
            v, g = vg.final_verdict("SUCCESS", "PASS", d, network=False)
            self.assertEqual(v, "PR_OPEN_UNVERIFIED", (ci, g["failures"], g["notes"]))
            self.assertEqual(g["states"]["completed"]["value"], "no")
            self.assertEqual(g["completion_state"], "PR_OPEN_UNVERIFIED")
            self.assertEqual(attempts.stage_for("SUCCESS", v), "PR_OPEN_UNVERIFIED")

    def test_green_head_ci_passes(self):
        d = make_task(self.root, "green")
        v, g = vg.final_verdict("SUCCESS", "PASS", d, network=False)
        self.assertEqual(v, "PASS", (g["failures"], g["notes"]))
        self.assertEqual(attempts.stage_for("SUCCESS", v), "VERIFIED")

    def test_script_fail_never_upgraded(self):
        d = make_task(self.root, "green")
        self.assertEqual(vg.final_verdict("SUCCESS", "FAIL", d, network=False)[0], "FAIL")

    def test_unverified_is_not_relaunched(self):
        src = Path(attempts.__file__).read_text()
        self.assertIn('"PR_OPEN_UNVERIFIED") or not should_retry', src)
        d = make_task(self.root, "pending")
        (d / "VERIFIED.md").write_text("VERDICT: PR_OPEN_UNVERIFIED\n")
        self.assertEqual(attempts.verified_status(d, "SUCCESS"), "PR_OPEN_UNVERIFIED")

    def test_recheck_flips_once_when_ci_turns_green(self):
        home = Path(self.root) / "home"
        (home / "agent-queue" / "dispatch").mkdir(parents=True)
        d = make_task(home, "pending")
        (d / "VERIFIED.md").write_text("VERDICT: PR_OPEN_UNVERIFIED\nMethod: script\n")
        r1 = vg.recheck_open_prs(queue=home / "agent-queue", network=False)
        self.assertEqual([x["verdict"] for x in r1], ["PR_OPEN_UNVERIFIED"])
        self.assertTrue((d / "VERIFIED.md").read_text().startswith("VERDICT: PR_OPEN_UNVERIFIED"))
        saved = json.loads((d / "DELIVERY.json").read_text())
        saved["prs"][0]["evidence"]["head_ci"]["state"] = "green"
        (d / "DELIVERY.json").write_text(json.dumps(saved))
        r2 = vg.recheck_open_prs(queue=home / "agent-queue", network=False)
        self.assertEqual([x["verdict"] for x in r2], ["PASS"])
        self.assertTrue((d / "VERIFIED.md").read_text().startswith("VERDICT: PASS"))
        self.assertEqual((d / "STAGE").read_text().strip(), "VERIFIED")
        self.assertEqual(vg.recheck_open_prs(queue=home / "agent-queue", network=False), [], "idempotent: nothing left to recheck")

    def test_claude_window_lane_has_the_same_gate(self):
        sh = (_rt.AQ / "projects" / "claude-onboarding" / "claude.sh").read_text()
        self.assertIn("PR_OPEN_UNVERIFIED", sh)
        self.assertIn("verify_gate.py\" assess", sh)


if __name__ == "__main__":
    unittest.main()
