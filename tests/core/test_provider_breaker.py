import datetime as dt
import unittest

from _base import CoreCase
from core.provider_breaker import ProviderBreaker, classify_log
from core.dispatch import run_once
from core.ticketqueue import TicketQueue


SAMPLE_LOGS = (
    "ERROR: unexpected status 503 Service Unavailable\n",
    "ERROR: stream error: connection reset by peer\n",
    "AGY_ERROR: upstream unavailable\n",
)


class ProviderBreakerTests(CoreCase):
    def test_replays_sample_provider_logs(self):
        for sample in SAMPLE_LOGS:
            with self.subTest(sample=sample):
                self.assertEqual(classify_log(sample), "outage")
        self.assertIsNone(classify_log("The report mentions an ERROR: unexpected status 503\n"))
        self.assertIsNone(classify_log("> ERROR: stream error (quoted example)\n"))
        self.assertIsNone(classify_log(SAMPLE_LOGS[0], outcome="success"))

    def test_repeated_outage_logs_hold_shared_provider_and_probe_once(self):
        breaker = ProviderBreaker(self.cfg.state_dir, base_cooldown=60, max_cooldown=300)
        start = dt.datetime(2026, 12, 11, 6, 0).astimezone()
        for index, sample in enumerate(SAMPLE_LOGS):
            self.assertEqual(classify_log(sample), "outage")
            breaker.record_failure("codex", classify_log(sample), start + dt.timedelta(seconds=index))
        self.assertEqual(breaker.state("codex")["state"], "open")
        self.assertEqual(breaker.allow("codex", start + dt.timedelta(seconds=10)),
                         (False, "open until " + breaker.state("codex")["retry_after"]))
        after_cooldown = start + dt.timedelta(seconds=65)
        self.assertEqual(breaker.allow("codex", after_cooldown), (True, "half_open probe"))
        self.assertEqual(breaker.allow("codex", after_cooldown + dt.timedelta(seconds=1)),
                         (False, "half_open probe already running"))
        breaker.record_success("codex", after_cooldown + dt.timedelta(seconds=2))
        self.assertEqual(breaker.state("codex")["state"], "closed")
        self.assertEqual(breaker.allow("codex", after_cooldown + dt.timedelta(seconds=3)), (True, "closed"))

    def test_other_provider_and_disabled_switch(self):
        breaker = ProviderBreaker(self.cfg.state_dir, base_cooldown=1, max_cooldown=1)
        now = dt.datetime.now().astimezone()
        for i in range(3):
            breaker.record_failure("codex", "outage", now + dt.timedelta(seconds=i))
        self.assertTrue(breaker.allow("claude", now)[0])
        (breaker.dir / "DISABLED").touch()
        self.assertEqual(breaker.allow("codex", now), (True, "provider breaker disabled"))

    def test_dispatch_holds_lanes_for_open_runner_provider(self):
        self.cfg.runner = "auto"
        self.pack.data["lanes"]["default"]["runner"] = "codex"
        breaker = ProviderBreaker(self.cfg.state_dir)
        now = dt.datetime.now().astimezone()
        for i in range(3):
            breaker.record_failure("codex", "outage", now + dt.timedelta(seconds=i))
        TicketQueue(self.cfg.state_dir).create("queued codex work")
        result = run_once(self.cfg, self.pack, runner_fn=lambda *args: self.fail("provider hold launched work"))
        self.assertEqual(result["action"], "idle")
        self.assertIn("default", result["skipped_lanes"])
        self.assertTrue(result["skipped_lanes"]["default"].startswith("open until"))


if __name__ == "__main__":
    unittest.main()
