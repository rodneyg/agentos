"""Incident R6 (Nov 23 2026): the evening report counted 'eligible' headless work that dispatch_pass refused
with dispatch-codex-budget-skip, and the monitor brief printed DEFERRED and BLOCKED outcomes as VERIFY_FAILED.
Fix: capacity_guardian._eligible_ready skips RESULT.md folders and budget-refused Codex tickets (Codex-free
handoff/outreach and tier-A tickets stay eligible); headless_guard does not generate Codex specs once the
daily budget is spent; the brief keeps DEFERRED/BLOCKED labels."""
import re
import time
import os
os.environ["CODEX_QUOTA_PCT_THROTTLE"] = "1"  # t1285u: legacy daily-count replay; production default is off
import unittest
from unittest import mock
from _rt import Base, make_task, TOOLS
import capacity_guardian as cg
import codex_quota


class EligibleHonest(Base):
    def _spend(self, n=3):
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "CODEX_DAILY_BUDGET").write_text(f"{n}\n")
        for i in range(n):
            codex_quota.record_launch(self.queue, f"T-{i}", 2, time.time())

    def test_result_and_budget_refused_not_eligible(self):
        ready = self.queue / "ready"
        make_task(ready, "T-901", "topup-lint-cleanup")                       # tier D Codex
        make_task(ready, "T-902", "reply-recruiter-followup")                  # tier A Codex
        make_task(ready, "T-903", "handoff-dots-apply-1123-1900")             # Codex-free runner
        make_task(ready, "T-904", "topup-audit", result="STATUS: SUCCESS\n")  # finished in place
        make_task(ready, "T-905", "gemini-scout", lane="gemini")
        names = lambda: sorted(f.name.split("-")[1] for f in cg._eligible_ready(self.queue))
        p = mock.patch.object(cg, "_gemini_blocked", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        self.assertEqual(names(), ["901", "902", "903", "905"])
        self._spend()
        self.assertEqual(names(), ["902", "903", "905"])
        self.assertEqual(len(cg._eligible_ready(self.queue, budget_aware=False)), 4)

    def test_hold_future_and_blocked_provider_not_eligible(self):
        ready = self.queue / "ready"
        make_task(ready, "T-911", "reply-recruiter-a", hold=True)
        make_task(ready, "T-912", "reply-recruiter-b", not_before="2099-01-01 00:00")
        make_task(ready, "T-913", "gemini-scout", lane="gemini")
        make_task(ready, "T-914", "reply-recruiter-c")
        with mock.patch.object(cg, "_gemini_blocked", return_value=True):
            self.assertEqual([f.name for f in cg._eligible_ready(self.queue)], ["T-914-reply-recruiter-c"])
        with mock.patch.object(cg, "_gemini_blocked", return_value=False):
            self.assertEqual(len(cg._eligible_ready(self.queue)), 2)

    def test_headless_guard_skips_generation_when_budget_spent(self):
        import headless_guard as hg
        self.assertFalse(hg._codex_budget_spent(self.queue))
        self._spend()
        self.assertTrue(hg._codex_budget_spent(self.queue))

    def test_brief_keeps_deferred_and_blocked_labels(self):
        src = (TOOLS / "build_monitor_brief.py").read_text()
        self.assertIn('"DEFERRED": "DEFERRED"', src)
        self.assertIn('"BLOCKED": "BLOCKED"', src)
        self.assertNotIn('("EMPTY" if verdict == "EMPTY" else "VERIFY_FAILED")', src)


if __name__ == "__main__":
    unittest.main()
