"""R5 Nov 23 2026: stale VERCEL_PAUSED.flag must self-clear when the site returns 200."""
import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path.home() / "agent-queue" / "tools"))
import funnels, products_registry


class VercelPauseR5(unittest.TestCase):
    def _flag(self, td):
        f = Path(td) / "state" / "VERCEL_PAUSED.flag"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("billing pause")
        return f

    def test_registry_clears_flag_on_200(self):
        with tempfile.TemporaryDirectory() as td:
            f = self._flag(td)
            self.assertFalse(products_registry.vercel_paused(flag=f, fetch=lambda u, t: (200, "ok")))
            self.assertFalse(f.exists())
            self.assertTrue(f.with_suffix(".flag.cleared").exists())

    def test_registry_keeps_pause_on_402(self):
        with tempfile.TemporaryDirectory() as td:
            f = self._flag(td)
            self.assertTrue(products_registry.vercel_paused(flag=f, fetch=lambda u, t: (402, "")))
            self.assertTrue(f.exists())

    def test_registry_default_fetch_is_defined(self):
        # regression: the old code referenced an undefined `fetch` and always returned True
        self.assertTrue(callable(products_registry._curl))
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(products_registry.vercel_paused(flag=Path(td) / "none.flag"))

    def test_funnels_uses_live_check_when_fetch_given(self):
        with tempfile.TemporaryDirectory() as td:
            f = self._flag(td)
            self.assertFalse(funnels.vouch_pause_flag_set(Path(td), fetch=lambda u, t: (200, "")))
            self.assertFalse(f.exists())

    def test_funnels_fixture_queue_keeps_file_semantics(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(funnels.vouch_pause_flag_set(Path(td)))
            self._flag(td)
            self.assertTrue(funnels.vouch_pause_flag_set(Path(td)))


if __name__ == "__main__":
    unittest.main()
