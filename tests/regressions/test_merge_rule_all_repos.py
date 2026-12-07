"""t1529u follow-up: green-CI PRs merge without review in every repo, including
Safe, SafeAPI and phantom-audio-lab. Spending and security changes still need
Rodney's approval. The standing rule lives in TASK_RULES.md.
"""
import re
import sys
from pathlib import Path

_here = Path(__file__).resolve().parent
_aq = Path(__import__("os").environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
for _p in (_here, _aq / "tests" / "regressions"):
    if str(_p) not in __import__("sys").path:
        __import__("sys").path.insert(0, str(_p))
from _rt import AQ, Base, run  # noqa: E402
import discover as d  # noqa: E402
import pr_sweep  # noqa: E402


class MergeRuleAllRepos(Base):
    def rules(self) -> str:
        return (AQ / "TASK_RULES.md").read_text(encoding="utf-8")

    def test_every_repo_merges_without_review(self):
        text = self.rules()
        lowered = text.lower()
        self.assertIn(
            "merge green-ci prs with `gh pr merge --squash` after checks in every repo, "
            "including phantom audio lab, rodneyg/safe, and rodneyg/safeapi",
            lowered,
        )
        self.assertIn(
            "merges of green-ci prs need no review in every repo, including safe, "
            "safeapi and phantom-audio-lab",
            lowered,
        )
        self.assertTrue(
            "spending and security changes still need his approval" in lowered
            or "spending and security changes still need the owner's approval" in lowered,
            text,
        )
        self.assertTrue(
            "never `--auto`" in lowered or "never use `--auto`" in lowered,
            text,
        )
        self.assertNotIn("except Phantom Audio Lab, rodneyg/Safe, and rodneyg/SafeAPI", text)
        self.assertNotIn("never merge Phantom Audio Lab, rodneyg/Safe, or rodneyg/SafeAPI until review", text)
        self.assertNotIn("need no review except the Safe, SafeAPI and phantom-audio-lab repos", text)
        self.assertIsNone(re.search(r"never merge Phantom Audio Lab, rodneyg/Safe", text))

    def test_discover_and_pr_sweep_no_longer_exclude_those_repos(self):
        green = {
            "number": 14,
            "title": "WP1a CI workflow",
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "isDraft": False,
            "changedFiles": 2,
            "statusCheckRollup": [{"conclusion": "SUCCESS", "status": "COMPLETED"}],
        }
        for product, repo in (
            ("safe", "rodneyg/Safe"),
            ("safeapi", "rodneyg/SafeAPI"),
            ("phantom-audio-lab", "rodneyg/phantom-audio-lab"),
        ):
            self.assertEqual(d.classify_pr(green, product, repo), "merge", repo)
            self.assertFalse(pr_sweep.is_excluded(repo, 14), repo)
            self.assertEqual(pr_sweep.classify_lifecycle(green, repo), "merge", repo)
        blocked = {r.lower() for r in d.NO_AUTO_MERGE_REPOS} | {r.lower() for r in pr_sweep.EXCLUDED_REPOS}
        self.assertNotIn("rodneyg/safe", blocked)
        self.assertNotIn("rodneyg/safeapi", blocked)
        self.assertNotIn("rodneyg/phantom-audio-lab", blocked)
        # reserved individual PRs and --auto stay as they were
        self.assertTrue(pr_sweep.is_excluded("rodneyg/SafeDose", 502))
        self.assertEqual(pr_sweep.classify_lifecycle(dict(green, number=502), "rodneyg/SafeDose"), "skip-excluded")
        sweep_src = Path(pr_sweep.__file__).read_text(encoding="utf-8")
        self.assertIn("never `--auto`", sweep_src)
        self.assertNotIn("gh pr merge --auto", sweep_src)
        lowered_rules = self.rules().lower()
        self.assertTrue(
            "spending and security changes still need his approval" in lowered_rules
            or "spending and security changes still need the owner's approval" in lowered_rules
        )


if __name__ == "__main__":
    run()
