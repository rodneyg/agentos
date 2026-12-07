"""Incident: Chrome tab and RSS growth made the Mini heavy and stalled screen/browser lanes; the reaper
must kill only orphan automation browsers and flag heavy correctly (Nov 20 2026).
Also pins the chrome_pressure.is_heavy(queue, metrics) signature that test_sysintel_1120 still
called with the old one-argument form.
"""
import inspect
from _rt import Base, run_unit, run
import chrome_pressure


class ChromeHeavy(Base):
    def test_reaper_and_heavy(self):
        cls = None
        mod = run_unit(self, "test_chrome_reaper", [])
        for name in dir(mod):
            obj = getattr(mod, name)
            if isinstance(obj, type) and hasattr(obj, "test_heavy_from_tab_cap_and_from_rss"):
                cls = name
        self.assertIsNotNone(cls)
        run_unit(self, "test_chrome_reaper", [f"{cls}.test_heavy_from_tab_cap_and_from_rss",
                                              f"{cls}.test_spares_user_chrome_and_shared_cft",
                                              f"{cls}.test_kills_orphan_automation_browser"])
        heavy, metrics = chrome_pressure.is_heavy(self.queue, {"heavy": True})
        self.assertTrue(heavy)
        self.assertEqual(list(inspect.signature(chrome_pressure.is_heavy).parameters)[:2], ["queue", "metrics"])


if __name__ == "__main__":
    run()
