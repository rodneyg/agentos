"""Standing rule Nov 26 2026: rodneyg/Safe, rodneyg/SafeAPI and phantom-audio-lab
green-CI PRs are squash-merged without review. Spending and security still need approval.
"""
from pathlib import Path
from _rt import Base, run
import discover as d
import claude_window_supervisor as cws


class SafeMergeExclusion(Base):
    def test_discover_merges_safe_and_safeapi_when_green(self):
        green = {
            "number": 14,
            "title": "WP1a CI workflow",
            "mergeable": "MERGEABLE",
            "statusCheckRollup": [{"conclusion": "SUCCESS"}],
        }
        self.assertEqual(d.classify_pr(green, "safe"), "merge")
        self.assertEqual(d.classify_pr(green, "safeapi"), "merge")
        self.assertEqual(d.classify_pr(green, "", repo="rodneyg/Safe"), "merge")
        self.assertEqual(d.classify_pr(green, "", repo="rodneyg/SafeAPI"), "merge")
        self.assertEqual(d.classify_pr(green, "phantom-audio-lab", "rodneyg/phantom-audio-lab"), "merge")
        self.assertNotIn("rodneyg/safe", {r.lower() for r in d.NO_AUTO_MERGE_REPOS})
        self.assertNotIn("rodneyg/safeapi", {r.lower() for r in d.NO_AUTO_MERGE_REPOS})
        self.assertNotIn("rodneyg/phantom-audio-lab", {r.lower() for r in d.NO_AUTO_MERGE_REPOS})

    def test_claude_supervisor_skips_safe_slugs(self):
        self.assertIn("safe-ios", cws.SKIP_NAME)
        self.assertIn("safeapi", cws.SKIP_NAME)


if __name__ == "__main__":
    run()
