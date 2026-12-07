"""Nov 24 2026: Codex Cloud empty diffs on review-and-ready / gh pr ready
tickets were marked RUN_FAILED even when no code change was needed (T-14827,
T-14830, T-14831, T-14832). Ordinary code tickets must still fail."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))


class CloudEmptyDiff(Base):
    def setUp(self):
        super().setUp()
        sys.modules.pop("cloud_run", None)
        import cloud_run
        self.cr = cloud_run

    def _task(self, name, body):
        path = Path(self.home) / name
        path.mkdir(parents=True)
        (path / "TASK.md").write_text(body, encoding="utf-8")
        return path

    def test_review_and_ready_empty_diff_is_ok(self):
        task = self._task(
            "T-14827-review-safedose-pr-670-robots-sitemap-canonical-og-tags",
            "# T-14827 Review and ready SafeDose draft PR 670\n\n"
            "If sound and CI is green, run `gh pr ready` so the merge generator "
            "squash-merges it. Do not merge in this task.\n",
        )
        self.assertTrue(self.cr.review_only_task(task))
        self.assertTrue(self.cr.empty_diff_is_ok(task))

    def test_gh_pr_ready_in_task_body_is_enough(self):
        task = self._task(
            "T-99999-safedose-pr-670-followup",
            "Outcome: review the existing PR and run gh pr ready if CI is green.\n",
        )
        self.assertTrue(self.cr.review_only_task(task))
        self.assertTrue(self.cr.empty_diff_is_ok(task))

    def test_ordinary_code_ticket_empty_diff_still_fails(self):
        task = self._task(
            "T-10000-safedose-add-robots-txt",
            "Add a robots.txt and open a pull request with the change.\n",
        )
        self.assertFalse(self.cr.review_only_task(task))
        self.assertFalse(self.cr.empty_diff_is_ok(task))

    def test_plain_code_review_without_ready_step_is_not_exempt(self):
        task = self._task(
            "T-10001-review-comments-on-design",
            "Leave review comments on the design doc. Push a code change if needed.\n",
        )
        self.assertFalse(self.cr.review_only_task(task))
        self.assertFalse(self.cr.empty_diff_is_ok(task))
