"""Incident: retry storm, 77 capacity-retried in one guardian tick at 7:53 PM ET Nov 20 2026
(events.log). Every failed Gemini-quota job was retried onto headless in one pass.
Fix (already live, guarded here): MAX_RETRIES_PER_TICK = 3; the rest are skipped this tick.
"""
from _rt import Base, make_task, run
import capacity_guardian as cg


class RetryCap(Base):
    def test_no_more_than_three_retries_per_tick(self):
        folders = [make_task(self.home, f"T-66{n:02d}", "failed-job", result="STATUS: FAILED\n") for n in range(20)]
        got = []
        res = cg.retry_failures(self.queue, lambda *a: None, False,
                                hooks={"folders": folders, "retry": lambda q, f, d, dry: got.append(f.name) or True,
                                       "alert_fn": lambda *a, **k: None})
        self.assertLessEqual(len(res["retried"]), cg.MAX_RETRIES_PER_TICK)
        self.assertLessEqual(cg.MAX_RETRIES_PER_TICK, 3)
        self.assertGreaterEqual(len([s for s in res["skipped"] if "retry cap" in s[1]]), 17)


if __name__ == "__main__":
    run()
