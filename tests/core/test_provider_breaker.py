import datetime as dt
from pathlib import Path

from _base import CoreCase
from core.provider_breaker import ProviderBreaker, classify


class ProviderBreakerTests(CoreCase):
    def test_replays_provider_error_logs_and_ignores_narrative(self):
        log = self.tmp / "codex.log"
        fixtures = [
            ("ERROR: unexpected status 503 Service Unavailable\n", "outage"),
            ("ERROR: stream error: connection reset\n", "outage"),
            ("ERROR: You've hit your usage limit. Try again later.\n", "quota"),
            ("The report discussed a 503 outage but the runner succeeded.\n", None),
            ("", None),
        ]
        for sample, expected in fixtures:
            log.write_text(sample)
            self.assertEqual(classify(log, "codex", 1, 4), expected)
        log.write_text("ERROR: unexpected status 503\n")
        self.assertIsNone(classify(log, "codex", 1, 181))
        self.assertIsNone(classify(log, "codex", 0, 1))

    def test_provider_scope_cooldown_probe_and_recovery(self):
        br = ProviderBreaker(self.cfg.state_dir, base_cooldown=60, max_cooldown=120)
        t0 = dt.datetime(2026, 12, 8, 10, 0).astimezone()
        for _ in range(2):
            br.record_failure("codex", now=t0)
        self.assertTrue(br.allow("codex", t0)[0])
        br.record_failure("codex", now=t0)
        self.assertFalse(br.allow("codex", t0)[0])
        self.assertTrue(br.allow("claude", t0)[0])
        later = t0 + dt.timedelta(seconds=61)
        self.assertEqual(br.allow("codex", later), (True, "half_open probe"))
        self.assertFalse(br.allow("codex", later)[0])
        br.record_success("codex", later)
        self.assertEqual(br.state("codex")["state"], "closed")

    def test_quota_opens_immediately(self):
        br = ProviderBreaker(self.cfg.state_dir)
        br.record_failure("codex", "quota")
        self.assertFalse(br.allow("codex")[0])
