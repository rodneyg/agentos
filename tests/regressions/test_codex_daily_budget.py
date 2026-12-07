"""t1151u: daily Codex budget with priority gate (A always, A/B after 60%, A only after 100%)."""
import time
import os
os.environ["CODEX_QUOTA_PCT_THROTTLE"] = "1"  # t1285u: legacy pacing replay; production default is off
import unittest
from _rt import Base


class CodexBudget(Base):
    def test_gate(self):
        import codex_quota as c
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "CODEX_DAILY_BUDGET").write_text("10\n")
        now = time.time()
        self.assertTrue(c.budget_allows(self.queue, 3, now)[0])
        for i in range(6):
            c.record_launch(self.queue, f"T-{i}", 2, now)
        self.assertFalse(c.budget_allows(self.queue, 2, now)[0])
        self.assertTrue(c.budget_allows(self.queue, 1, now)[0])
        for i in range(4):
            c.record_launch(self.queue, f"T-x{i}", 0, now)
        self.assertFalse(c.budget_allows(self.queue, 1, now, pace=(False, "closed"))[0])  # 1123-2100: pure budget path
        self.assertTrue(c.budget_allows(self.queue, 0, now)[0])
        self.assertTrue(c.budget_allows(self.queue, 3, now + 86400 * 2)[0])


if __name__ == "__main__":
    unittest.main()
