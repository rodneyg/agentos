"""Incident: low-utilization night read as busy (Nov 19 to 20 2026). The morning proof stretched the
last dispatch-capacity sample across hours with no samples (dispatcher dead, deferred or paused),
so an outage counted as full capacity.
Fix: a sample stands for at most SAMPLE_MAX_GAP_MIN (5) minutes; unsampled time and window edges
count as idle; report unsampled_min and low_utilization.
"""
import datetime as dt
from _rt import Base, write_events, run
import capacity_guardian as cg


class MorningProofOutage(Base):
    def test_four_hour_gap_counts_as_idle(self):
        start = dt.datetime(2026, 11, 19, 22, 0)
        end = dt.datetime(2026, 11, 20, 4, 0)
        lines = []
        t = start
        while t < start + dt.timedelta(hours=1):  # one busy hour, then the dispatcher dies
            lines.append((t, "watchdog", "dispatch-capacity", "live=12 cap=12 base=16"))
            t += dt.timedelta(minutes=1)
        lines.append((start + dt.timedelta(hours=5, minutes=30), "watchdog", "dispatch-capacity", "live=12 cap=12"))
        write_events(self.queue, lines)
        rep = cg.build_morning_proof(self.queue, now=end, window_start=start, window_end=end, docs_fn=lambda *a, **k: {})
        self.assertGreaterEqual(rep["unsampled_min"], 260, rep)
        self.assertTrue(rep["low_utilization"], "a night with 4.5 dead hours must be flagged")
        self.assertLess(rep["busy_pct_live_gt_2"], 40)

    def test_no_samples_is_all_idle(self):
        start = dt.datetime(2026, 11, 19, 22, 0)
        end = dt.datetime(2026, 11, 20, 4, 0)
        rep = cg.build_morning_proof(self.queue, now=end, window_start=start, window_end=end, docs_fn=lambda *a, **k: {})
        self.assertEqual(rep["busy_pct_live_gt_2"], 0.0)
        self.assertTrue(rep["low_utilization"])


if __name__ == "__main__":
    run()
