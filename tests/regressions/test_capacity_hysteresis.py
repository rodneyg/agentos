"""Incident: Nov 20-21 overnight. Headless cap flipped between 20, 16, and 8 on
single load.csv samples. Morning showed strained at cap 8 with idle workers after
a one-minute load spike (often Spotlight) while memory was healthy.
Fix: drop only after sustained strain; restore only after sustained clearance.
"""
from _rt import Base, run
import capacity_guardian as cg


def sample(load, mem=70.0, live=6, cap=16, swap=6000, cores=12, stamp="x"):
    return {"load": load, "cores": cores, "mem": mem, "swap": swap, "live": live, "cap": cap, "stamp": stamp}


class CapacityHysteresis(Base):
    def _apply(self, cap):
        dest = self.queue / "dispatch" / "measured-cap.txt"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(f"HEADLESS_CAP={cap}\n", encoding="utf-8")

    def test_single_load_spike_does_not_drop_cap(self):
        self._apply(16)
        rows = [sample(10, mem=70, live=8, cap=16) for _ in range(6)]
        rows.append(sample(25, mem=80, live=6, cap=16))
        rec = cg.measured_concurrency(self.queue, rows=rows)
        self.assertEqual(rec["headless_cap"], 16, rec)

    def test_sustained_memory_strain_drops_to_8(self):
        self._apply(16)
        rows = [sample(10, mem=70, live=8, cap=16) for _ in range(4)]
        rows.extend([sample(10, mem=10, live=14, cap=16) for _ in range(3)])
        rec = cg.measured_concurrency(self.queue, rows=rows)
        self.assertEqual(rec["headless_cap"], 8, rec)

    def test_cap_restores_to_16_after_sustained_clearance(self):
        self._apply(8)
        rows = [sample(10, mem=10, live=14, cap=8) for _ in range(3)]
        rows.extend([sample(8, mem=60, live=6, cap=8) for _ in range(4)])
        rec = cg.measured_concurrency(self.queue, rows=rows)
        self.assertEqual(rec["headless_cap"], 16, rec)

    def test_one_clear_sample_does_not_restore_from_8(self):
        self._apply(8)
        rows = [sample(22, mem=10, live=14, cap=8) for _ in range(4)]
        rows.append(sample(8, mem=60, live=4, cap=8))
        rec = cg.measured_concurrency(self.queue, rows=rows)
        self.assertEqual(rec["headless_cap"], 8, rec)

    def test_healthy_window_restores_to_20(self):
        self._apply(16)
        rows = [sample(6, mem=50, live=8, cap=16, swap=4000) for _ in range(8)]
        rec = cg.measured_concurrency(self.queue, rows=rows)
        self.assertEqual(rec["headless_cap"], 20, rec)


if __name__ == "__main__":
    run()
