#!/usr/bin/env python3
import tempfile
import unittest
from pathlib import Path

import overnight_forecast as of


class OvernightForecastTests(unittest.TestCase):
    def test_format_includes_forecast_and_prevented_lessons(self):
        with tempfile.TemporaryDirectory() as t:
            q = Path(t)
            of.save(q, {
                "economic_actions": {"count": "12 scouts / ~6 agent-hours", "note": "30 min each"},
                "investigations": {"count": "3 strategies"},
                "maintenance": {"count": "disk + board flush"},
                "runtimes_note": "scouts typically 20-40 min",
                "depends_on_discovery": "headless apply lane stays empty until non-captcha roles appear",
            })
            text = of.format_comparison(q, actual={"economic_actions": {"count": "4 verified"}})
            self.assertIn("Economic actions: forecast 12 scouts / ~6 agent-hours, actual 4 verified", text)
            self.assertIn("15 GiB", text)
            self.assertIn("8 pm clock stop", text.lower())


if __name__ == "__main__":
    unittest.main()
