import datetime as dt
import tempfile
import unittest
from pathlib import Path

from core.provider_breaker import ProviderBreaker


class ProviderBreakerTests(unittest.TestCase):
    def test_replays_outage_logs_and_holds_provider(self):
        with tempfile.TemporaryDirectory() as root:
            breaker = ProviderBreaker(Path(root), fails_to_open=2, base_cooldown=300)
            log = Path(root) / "runner.log"
            now = dt.datetime(2026, 12, 14, 12, 0)
            samples = (
                "ERROR: unexpected status 503 from provider\n",
                "ERROR: stream error while waiting for response\n",
            )
            for sample in samples:
                log.write_text(sample)
                state = breaker.record_log("codex", log, now)
                now += dt.timedelta(seconds=1)
            self.assertEqual(state["state"], "open")
            self.assertEqual(state["trips"], 1)
            self.assertFalse(breaker.allow("codex", now)[0])
            probe_at = now + dt.timedelta(minutes=6)
            self.assertTrue(breaker.allow("codex", probe_at)[0])
            self.assertFalse(breaker.allow("codex", probe_at)[0])
            log.write_text("runner completed normally\n")
            self.assertEqual(breaker.record_log("codex", log, probe_at)["state"], "closed")

    def test_ignores_narrative_and_task_errors(self):
        with tempfile.TemporaryDirectory() as root:
            breaker = ProviderBreaker(Path(root), fails_to_open=1)
            log = Path(root) / "runner.log"
            now = dt.datetime(2026, 12, 14, 12, 0)
            for sample in (
                "The docs mention ERROR: unexpected status 503 as an example.\n",
                "ERROR: task output failed validation\n",
            ):
                log.write_text(sample)
                state = breaker.record_log("claude", log, now)
                self.assertNotEqual(state.get("state"), "open")
            self.assertTrue(breaker.allow("claude", now)[0])


if __name__ == "__main__":
    unittest.main()
