"""Incident: Nov 26 2026 9:05 PM ET (t1553u overnight readiness).
T-99484123229957945 squash-merged vouch #202 (merge commit 97872b764c on main). RESULT.md said "PR #202"
and kept the URL only in pr.tsv, so delivery_outcomes.ensure_delivery_evidence found no PR URL, collected
no evidence, and check_task_evidence failed the real merge as "claimed merged without a merge commit".
Fix: fall back to PR URLs in pr.tsv or evidence/pr.tsv. Merged state still comes from the collector.
"""
import json
import tempfile
import unittest
from pathlib import Path
from _rt import run
import delivery_outcomes as do

URL = "https://github.com/rodneyg/vouch/pull/202"


class PrTsvFallback(unittest.TestCase):
    def _folder(self, tmp, result, tsv=True):
        d = Path(tmp)
        (d / "RESULT.md").write_text(result)
        (d / "TASK.md").write_text("Merge PR #202 in rodneyg/vouch (squash).\n")
        if tsv:
            (d / "pr.tsv").write_text(f"pr_url\tstatus\tevidence\n{URL}\tmerged\tevidence/pr-202.json\n")
        return d

    def test_url_only_in_pr_tsv_is_audited(self):
        seen = []

        def collector(repo, number, task_md):
            seen.append((repo, number))
            return {"pr": {"url": URL, "merged": True, "merge_sha": "97872b764c7e2adcd33a5b5f7a65caed3ee8cfd1",
                           "base": "main", "default_branch": "main"}}
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "STATUS: SUCCESS\nCounts: 1 PR merged.\nRan gh pr merge 202 --squash.\n\n## How we verified\n- state MERGED\n")
            self.assertTrue(do.ensure_delivery_evidence(d, collector=collector))
            self.assertEqual(seen, [("rodneyg/vouch", 202)])
            saved = json.loads((d / "DELIVERY.json").read_text())
            ev = saved["prs"][0]["evidence"]
            states = do.classify((d / "RESULT.md").read_text(), ev)
            self.assertTrue(states["pr_merged"])
            self.assertNotIn("claimed merged without a merge commit on the default branch", states["overclaims"])

    def test_unmerged_pr_still_fails_the_claim(self):
        def collector(repo, number, task_md):
            return {"pr": {"url": URL, "merged": False, "merge_sha": "", "base": "main"}}
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "STATUS: SUCCESS\nPR merged.\n\n## How we verified\n- x\n")
            do.ensure_delivery_evidence(d, collector=collector)
            ev = json.loads((d / "DELIVERY.json").read_text())["prs"][0]["evidence"]
            self.assertFalse(do.classify((d / "RESULT.md").read_text(), ev)["pr_merged"])

    def test_no_pr_anywhere_collects_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "STATUS: SUCCESS\n\n## How we verified\n- x\n", tsv=False)
            self.assertFalse(do.ensure_delivery_evidence(d, collector=lambda *a: {}))


if __name__ == "__main__":
    run()
