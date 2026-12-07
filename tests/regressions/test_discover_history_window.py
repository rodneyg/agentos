"""Incident: Nov 20-21 overnight. discover.failed_and_done_keys treated every
historical issue: and pr: key as done forever, so 14 still-open SafeDose issues
and failing PRs reported as 0 auto-queueable after earlier tasks had finished.
Fix: completed or failed keys only block for 36 hours; currently queued keys still block.
"""
import os
import time
from _rt import Base, make_task, run
import discover


class HistoryWindow(Base):
    def test_old_completed_issue_is_not_done_forever(self):
        folder = make_task(self.queue / "completed", "T-50", "safedose-issue-550-fix", result="STATUS: SUCCESS\nissue:safedose:550 closed\n")
        # Make the result look 40 hours old.
        old = time.time() - 40 * 3600
        os.utime(folder / "RESULT.md", (old, old))
        os.utime(folder, (old, old))
        done, failed, titles = discover.failed_and_done_keys(self.queue, self.home)
        self.assertNotIn("issue:safedose:550", done)
        self.assertNotIn("issue:safedose:550", failed)

    def test_recent_or_queued_issue_is_still_deduped(self):
        make_task(self.queue / "ready", "T-51", "issue-safedose-551", result=None)
        # Put the key in the folder name so the scanner sees it.
        ready = self.queue / "ready"
        # Rename would break make_task path; write a sibling with the key in the name.
        make_task(self.queue / "ready", "T-52", "x-issue:safedose:551-fix")
        done, failed, titles = discover.failed_and_done_keys(self.queue, self.home)
        self.assertIn("issue:safedose:551", done)

    def test_recent_completed_still_blocks(self):
        make_task(self.queue / "completed", "T-53", "pr-vouch-12-fix", result="STATUS: SUCCESS\npr:vouch:12 fixed\n")
        done, failed, titles = discover.failed_and_done_keys(self.queue, self.home)
        self.assertIn("pr:vouch:12", done)


if __name__ == "__main__":
    run()
