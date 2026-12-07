#!/usr/bin/env python3
"""TempleToss Product Hunt launch must not be re-seeded; touch work stays."""

from pathlib import Path
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import distribution_exclusions as de  # noqa: E402
import overnight_topup as ot  # noqa: E402


REASON = "Rodney: no PH launch"


class DistributionExclusionsTests(unittest.TestCase):
    def test_ph_kit_review_is_excluded(self):
        got = de.reason_for(
            title="Review the TempleToss Product Hunt Dec 8 kit in PR 8",
            keys=["templetoss-ph-dec8-kit", "pr:templetoss:8"],
            area="TempleToss",
        )
        self.assertEqual(got, REASON)

    def test_ph_gallery_and_schedule_is_excluded(self):
        got = de.reason_for(
            title="T-1467 TempleToss: Product Hunt gallery, gameplay GIF and scheduled Dec 8 launch",
            slug="t-1467-templetoss-ph-gallery-dec8",
        )
        self.assertEqual(got, REASON)

    def test_touch_controls_stay_allowed(self):
        got = de.reason_for(
            title="Build remaining TempleToss mobile touch control fixes for issue 1",
            keys=["templetoss-mobile-touch-remaining", "issue:templetoss:1"],
            area="TempleToss",
        )
        self.assertEqual(got, "")

    def test_touch_title_mentioning_old_launch_date_stays_allowed(self):
        got = de.reason_for(
            title="TempleToss: build and test mobile touch controls before Dec 8 Product Hunt launch",
            keys=["templetoss-touch-controls"],
            area="TempleToss",
        )
        self.assertEqual(got, "")

    def test_mobile_pr_review_stays_allowed(self):
        got = de.reason_for(
            title="Review TempleToss mobile PRs 5 7 10 11 against issue 1",
            purpose="Product Hunt is Dec 8 and issue 1 is still open: fix mobile web.",
            keys=["templetoss-mobile-pr-review-issue-1"],
            area="TempleToss",
        )
        self.assertEqual(got, "")

    def test_is_blocked_hooks_the_exclusion(self):
        self.assertEqual(
            ot.is_blocked(
                "Review the TempleToss Product Hunt Dec 8 kit in PR 8",
                "research",
                purpose="Audit the kit. Do not submit.",
            ),
            REASON,
        )
        self.assertFalse(
            ot.is_blocked(
                "Build remaining TempleToss mobile touch control fixes for issue 1",
                "code",
                purpose="Implement remaining iPhone SE and touch-control gaps. Do not submit to Product Hunt.",
            )
        )

    def test_fetch_topup_drops_ph_kit_keeps_touch(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp)
            (queue / "next-queue").mkdir()
            (queue / "next-queue" / "TOPUP.md").write_text(
                """## TempleToss

### Review the TempleToss Product Hunt Dec 8 kit in PR 8
- Estimate: 45m
- Category: research
- Area: TempleToss
- Keys: templetoss-ph-dec8-kit, pr:templetoss:8
- Purpose: Audit the Dec 8 kit. Do not submit.
- Outcome: A kit completeness report.
- VERIFY: evidence/ includes the inventory.

### Build remaining TempleToss mobile touch control fixes for issue 1
- Estimate: 60m
- Category: code
- Area: TempleToss
- Keys: templetoss-mobile-touch-remaining, issue:templetoss:1
- Purpose: Close remaining touch-control gaps. Do not submit to Product Hunt.
- Outcome: An unmerged PR with tests, or proof issue 1 is closed.
- VERIFY: evidence/ includes viewport test logs.
""",
                encoding="utf-8",
            )
            items = ot.fetch_topup_items(queue)
            titles = [item["title"] for item in items]
            self.assertEqual(len(items), 1, titles)
            self.assertIn("mobile touch control", titles[0])
            self.assertFalse(any("Product Hunt" in t and "kit" in t.lower() for t in titles))

    def test_file_rules_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp)
            play = queue / "playbooks"
            play.mkdir()
            (play / "distribution-exclusions.txt").write_text(
                "Vouch\tvouch-fake-channel-xyz\tfile rule reason\n",
                encoding="utf-8",
            )
            got = de.reason_for(
                title="Ship the Vouch vouch-fake-channel-xyz campaign",
                area="Vouch",
                queue=queue,
            )
            self.assertEqual(got, "file rule reason")


if __name__ == "__main__":
    raise SystemExit(unittest.main())
