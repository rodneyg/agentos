"""Incident: Nov 21 2026 T-9278 (accelerator and hackathon drafts) stayed FAILED while 20 retries of it
returned SUCCESS, and the failure-retry generator kept staging more (T-10106, T-10126) because it only
read the parent's own status. Fix: overnight_topup.fetch_day_failures consults retry_family_state, so a
successful retry closes the parent, a running retry blocks a duplicate, and two failed retries stop it.
"""
import os
import time
import datetime as dt
from _rt import Base, run
import overnight_topup as ot


def mk(root, name, status=None, text=""):
    d = root / name
    d.mkdir(parents=True)
    (d / "TASK.md").write_text("# t\n")
    if status:
        (d / "RESULT.md").write_text(f"STATUS: {status}\n\n{text or 'Counts: 1 found; target not met.'}\n")
    return d


class RetryFamily(Base):
    def setUp(self):
        super().setUp()
        self.home = self.queue / "home"
        self.home.mkdir()

    def specs(self):
        return [s["slug"] for s in ot.fetch_day_failures(self.queue, self.home, dt.datetime.now())]

    def test_failed_parent_with_no_retry_is_staged(self):
        mk(self.home, "T-9278-accelerator-hackathon-drafts", "FAILED")
        self.assertEqual(self.specs(), ["retry-t-9278-accelerator-hackathon-drafts"])

    def test_successful_retry_closes_the_parent(self):
        mk(self.home, "T-9278-accelerator-hackathon-drafts", "FAILED")
        mk(self.home, "T-9703-retry-t-9278-accelerator-hackathon-drafts", "SUCCESS", "Retried; 5 drafts.")
        self.assertEqual(ot.retry_family_state(self.queue, self.home, "T-9278-accelerator-hackathon-drafts"), "closed")
        self.assertEqual(self.specs(), [])

    def test_failed_sibling_retry_closed_by_later_success_in_chain(self):
        mk(self.home, "T-9278-accelerator-hackathon-drafts", "FAILED")
        mk(self.home, "T-9852-retry-t-9278-accelerator-drafts-insead", "FAILED")
        mk(self.home, "T-9890-retry-t-9852-retry-t-9278-accelerator-drafts-ins", "SUCCESS")
        self.assertEqual(self.specs(), [])

    def test_running_retry_blocks_a_duplicate(self):
        mk(self.home, "T-9278-accelerator-hackathon-drafts", "FAILED")
        mk(self.queue / "ready", "T-10106-retry-t-9278-accelerator-hackathon-drafts")
        self.assertEqual(ot.retry_family_state(self.queue, self.home, "T-9278-accelerator-hackathon-drafts"), "inflight")
        self.assertEqual(self.specs(), [])

    def test_two_failed_retries_exhaust_the_family(self):
        mk(self.home, "T-9278-accelerator-hackathon-drafts", "FAILED")
        mk(self.home, "T-9703-retry-t-9278-accelerator-hackathon-drafts", "FAILED")
        self.assertEqual(len(self.specs()), 1, "one failed retry still allows exactly one more, not one per failed member")
        mk(self.home, "T-9721-retry-t-9278-accelerator-hackathon-drafts", "FAILED")
        self.assertEqual(self.specs(), [])


if __name__ == "__main__":
    run()
