"""Incident: Nov 27 2026 7:42 AM ET. T-994841232299592121510297 (fix-pr-vouch-245) merged vouch #245 (95d37e9 on main).
RESULT.md said "PR #245" with no URL and there was no pr.tsv, so no evidence was collected and the real merge was
failed as "claimed merged without a merge commit". Fix: resolve bare PR numbers in RESULT.md against PR URLs in TASK.md.
"""
import json
import tempfile
import unittest
from pathlib import Path
from _rt import run
import delivery_outcomes as do

URL = "https://github.com/rodneyg/vouch/pull/245"
OTHER = "https://github.com/rodneyg/vouch/pull/199"


class TaskMdFallback(unittest.TestCase):
    def _folder(self, tmp, result):
        d = Path(tmp)
        (d / "RESULT.md").write_text(result)
        (d / "TASK.md").write_text(f"Fix {URL}. Related context: {OTHER}.\n")
        return d

    def test_bare_number_resolves_to_task_url(self):
        seen = []

        def collector(repo, number, task_md):
            seen.append((repo, number))
            return {"pr": {"url": URL, "merged": True, "merge_sha": "95d37e9fed9f72a3d6e8b55780c1bbbc504b79f2",
                           "base": "main", "default_branch": "main"}}
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "STATUS: SUCCESS\n\nPR #245 was squash-merged.\n\n## How we verified\n- gh pr view 245 MERGED\n")
            self.assertTrue(do.ensure_delivery_evidence(d, collector=collector))
            self.assertEqual(seen, [("rodneyg/vouch", 245)])
            ev = json.loads((d / "DELIVERY.json").read_text())["prs"][0]["evidence"]
            states = do.classify((d / "RESULT.md").read_text(), ev)
            self.assertTrue(states["pr_merged"])
            self.assertNotIn("claimed merged without a merge commit on the default branch", states["overclaims"])

    def test_unmentioned_task_url_is_not_audited(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "STATUS: SUCCESS\n\nNothing to merge here.\n\n## How we verified\n- x\n")
            self.assertFalse(do.ensure_delivery_evidence(d, collector=lambda *a: {}))

    def test_unmerged_still_fails(self):
        def collector(repo, number, task_md):
            return {"pr": {"url": URL, "merged": False, "merge_sha": "", "base": "main"}}
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(tmp, "STATUS: SUCCESS\n\nPR #245 merged.\n\n## How we verified\n- x\n")
            do.ensure_delivery_evidence(d, collector=collector)
            ev = json.loads((d / "DELIVERY.json").read_text())["prs"][0]["evidence"]
            self.assertFalse(do.classify((d / "RESULT.md").read_text(), ev)["pr_merged"])


if __name__ == "__main__":
    run()
