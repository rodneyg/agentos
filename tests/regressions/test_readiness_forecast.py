"""t1151u: forecast counts only executable work; Codex held means 0 headless hours; backtest within 25%."""
import unittest
from _rt import Base


class Forecast(Base):
    def test_held_codex_counts_zero_and_window_caps(self):
        import readiness_forecast as f
        fc = f.forecast({"instinct": 40, "dots": 17, "outreach": 25, "headless": 0}, 630, {})
        self.assertEqual(fc["headless"]["busy_h"], 0.0)
        # Nov 22 backtest: actual activity was about 5.9 agent-hours; the old method said 9.
        self.assertLess(abs(fc["total_agent_h"] - 5.9) / 5.9, 0.25)
        big = f.forecast({"instinct": 1000}, 60, {})
        self.assertEqual(big["instinct"]["busy_h"], 1.0)
        self.assertEqual(fc["economic_h"], fc["total_agent_h"])
        self.assertEqual(fc["maintenance_h"], 0.0)
        mixed = f.forecast({"instinct": 10, "headless": 40}, 630, {"headless": 8})
        self.assertEqual(mixed["economic_h"], mixed["instinct"]["busy_h"])
        self.assertGreater(mixed["maintenance_h"], 0)


if __name__ == "__main__":
    unittest.main()
