"""Incident: discover.py treated PR merges as needing Rodney, so green PRs were
never auto-queued. Standing rule: the system squash-merges green PRs
(`gh pr merge --squash`, never --auto) and does not ask Rodney.

Dec 5 2026 (t2360u): fetch_github also honors pr_sweep's ship gate
(config/pr_sweep_gate.json). Defaults are merge_gate_enabled true (only store
or auto-deploy repos merge) and fix_staging_enabled false. tests/ is not
exported by agent-os-sync; when that contract changes, land a tests-only PR.
"""
import json
import shutil
import tempfile
from pathlib import Path

from _rt import Base, run
import discover as d


def _gate_queue(fix_staging=True, merge_gate=False, **extra):
    root = Path(tempfile.mkdtemp(prefix="aq-discover-gate-"))
    cfg = {"fix_staging_enabled": fix_staging, "merge_gate_enabled": merge_gate}
    cfg.update(extra)
    (root / "config").mkdir()
    (root / "config" / "pr_sweep_gate.json").write_text(json.dumps(cfg), encoding="utf-8")
    return root


class DiscoverMergeWhenGreen(Base):
    def test_merge_is_not_blocked(self):
        self.assertNotIn("merge", d.BLOCKED_CATEGORIES)
        self.assertEqual(d.block_reason("merge"), "")
        src = Path(d.__file__).read_text(encoding="utf-8")
        self.assertNotIn("PR merges and closes need Rodney", src)
        lane, model = d.route_lane("merge")
        self.assertEqual((lane, model), ("headless", "gpt-6.2-sol"))

    def test_classify_pr_green_fix_draft_reserved(self):
        green = {"number": 10, "title": "Fix", "mergeable": "MERGEABLE",
                 "statusCheckRollup": [{"conclusion": "SUCCESS"}]}
        red = {"number": 11, "title": "Fix", "mergeable": "MERGEABLE",
               "statusCheckRollup": [{"conclusion": "FAILURE", "name": "CI"}]}
        draft = {"number": 12, "title": "Fix", "isDraft": True, "mergeable": "MERGEABLE"}
        reserved = {"number": 474, "title": "Reserved", "mergeable": "MERGEABLE",
                    "statusCheckRollup": [{"conclusion": "SUCCESS"}]}
        self.assertEqual(d.classify_pr(green), "merge")
        self.assertEqual(d.classify_pr(red), "fix")
        self.assertEqual(d.classify_pr(draft), "skip")
        self.assertEqual(d.classify_pr(reserved, "safedose"), "skip")

    def test_fetch_github_queues_green_merge_and_fix(self):
        green = {"number": 99, "title": "Ready", "mergeable": "MERGEABLE", "isDraft": False,
                 "statusCheckRollup": [{"conclusion": "SUCCESS", "name": "CI"}]}
        red = {"number": 100, "title": "Broken", "mergeable": "MERGEABLE", "isDraft": False,
               "statusCheckRollup": [{"conclusion": "FAILURE", "name": "CI"}]}
        draft = {"number": 101, "title": "WIP", "isDraft": True, "mergeable": "MERGEABLE"}
        gate = _gate_queue(fix_staging=True, merge_gate=False)
        orig_repos, orig_gh, orig_q = d.REPOS, d._gh_json, d.QUEUE_DEFAULT
        try:
            d.QUEUE_DEFAULT = gate
            d.REPOS = [("rodneyg/demo", "Demo", "demo")]

            def fake(args):
                return [] if args[0] == "issue" else [green, red, draft]

            d._gh_json = fake
            sigs, _note = d.fetch_github()
            merge_sigs = [s for s in sigs if s.category == "merge"]
            fix_sigs = [s for s in sigs if s.url and s.url.endswith("/100")]
            self.assertEqual(len(merge_sigs), 1)
            self.assertIn("#99", merge_sigs[0].title)
            self.assertTrue(d.build_candidate(merge_sigs[0]).auto_queue)
            self.assertEqual(len(fix_sigs), 1)
            self.assertFalse(any("#101" in s.title for s in sigs))
        finally:
            d.REPOS = orig_repos
            d._gh_json = orig_gh
            d.QUEUE_DEFAULT = orig_q
            shutil.rmtree(gate, ignore_errors=True)

    def test_fetch_github_respects_ship_gate_defaults(self):
        """t2360u: a green PR in a repo with no store or auto-deploy path is not queued."""
        green = {"number": 99, "title": "Ready", "mergeable": "MERGEABLE", "isDraft": False,
                 "statusCheckRollup": [{"conclusion": "SUCCESS", "name": "CI"}]}
        gate = _gate_queue(fix_staging=False, merge_gate=True)
        orig_repos, orig_gh, orig_q = d.REPOS, d._gh_json, d.QUEUE_DEFAULT
        try:
            d.QUEUE_DEFAULT = gate
            d.REPOS = [("rodneyg/demo", "Demo", "demo")]
            d._gh_json = lambda args: [] if args[0] == "issue" else [green]
            sigs, _note = d.fetch_github()
            self.assertEqual([s for s in sigs if s.category == "merge"], [])
        finally:
            d.REPOS = orig_repos
            d._gh_json = orig_gh
            d.QUEUE_DEFAULT = orig_q
            shutil.rmtree(gate, ignore_errors=True)


if __name__ == "__main__":
    run()
