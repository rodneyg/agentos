"""Incident: Spotlight (mds_stores) pinned CPU for long stretches and slowed every lane (Nov 20 2026).
Guard: spotlight_guard alerts only after 10 minutes high and clears on recovery
(pins tools/test_spotlight_guard.py).
"""
from _rt import Base, run_unit, run


class Spotlight(Base):
    def test_spotlight_guard(self):
        names = ["SpotlightGuardTests." + n for n in (
            "test_no_alert_on_first_high_sample", "test_alerts_after_ten_minutes_high",
            "test_does_not_alert_before_ten_minutes", "test_clears_state_when_cpu_drops")]
        run_unit(self, "test_spotlight_guard", names)


if __name__ == "__main__":
    run()
