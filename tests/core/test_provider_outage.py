import datetime as dt
from pathlib import Path

from _base import CoreCase
from core.provider_outage import ProviderOutageBreaker, classify_file, classify_log


class ProviderOutageTests(CoreCase):
    def test_sample_log_replay_trips_provider_breaker(self):
        samples = [
            ("ERROR: unexpected status 503 from provider\n", "codex", "FAILED", "codex"),
            ("ERROR: stream error while reading response\n", "codex", "FAILED", "codex"),
            ("ERROR: connection reset by peer\n", "codex", "FAILED", "codex"),
            ("AGY_ERROR: provider connection reset\n", "gemini", "FAILED", "agy"),
        ]
        br = ProviderOutageBreaker(self.cfg.state_dir, fails_to_open=3, base_cooldown=60)
        t0 = dt.datetime(2026, 1, 1, 9, 0).astimezone()
        for i, (log, runner, status, expected) in enumerate(samples):
            sample = self.tmp / ("sample-%d.log" % i)
            sample.write_text(log)
            provider = classify_file(sample, runner, status, run_seconds=12)
            self.assertEqual(provider, expected)
            br.record(provider, "failed", t0)
        self.assertFalse(br.allow("codex", t0)[0])
        self.assertTrue(br.allow("agy", t0)[0])

    def test_non_outage_logs_do_not_trip(self):
        self.assertIsNone(classify_log("The task report mentions HTTP 503 as an example.\n", "codex", "FAILED", 2))
        self.assertIsNone(classify_log("ERROR: You've hit your usage limit.\n", "codex", "FAILED", 2))
        self.assertIsNone(classify_log("ERROR: unexpected status 503\n", "codex", "FAILED", 181))
        self.assertIsNone(classify_log("ERROR: unexpected status 503\n", "codex", "SUCCESS", 2))

    def test_provider_recovery_closes_breaker(self):
        br = ProviderOutageBreaker(self.cfg.state_dir, fails_to_open=1, base_cooldown=60)
        t0 = dt.datetime(2026, 1, 1, 9, 0).astimezone()
        br.record("codex", "failed", t0)
        self.assertFalse(br.allow("codex", t0)[0])
        br.record("codex", "verified", t0)
        self.assertTrue(br.allow("codex", t0)[0])


if __name__ == "__main__":
    import unittest
    unittest.main()
