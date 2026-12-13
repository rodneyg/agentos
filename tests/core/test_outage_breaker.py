from core.outage_breaker import ProviderOutageBreaker, classify_log
from _base import CoreCase


class OutageBreakerTests(CoreCase):
    def test_replays_real_outage_and_ignores_narrative_sample(self):
        samples = [
            ("ERROR: unexpected status 503 from provider", "outage"),
            ("ERROR: stream error: connection reset", "outage"),
            ("ERROR: You've hit your usage limit. Try again later", "quota"),
            ("This report mentions an earlier 503 and usage limit", None),
            ("task failed: invalid input", None),
        ]
        for text, expected in samples:
            with self.subTest(text=text):
                self.assertEqual(classify_log(text), expected)

    def test_provider_breaker_opens_after_replayed_outage_logs(self):
        breaker = ProviderOutageBreaker(self.cfg.state_dir)
        sample = "ERROR: unexpected status 503 from provider"
        for _ in range(3):
            self.assertTrue(breaker.allow("codex")[0])
            breaker.record_log("codex", sample, returncode=1)
        allowed, reason = breaker.allow("codex")
        self.assertFalse(allowed)
        self.assertIn("open until", reason)
        self.assertTrue(breaker.allow("claude")[0])

    def test_verified_provider_run_resets_outage_breaker(self):
        breaker = ProviderOutageBreaker(self.cfg.state_dir)
        for _ in range(3):
            breaker.record_log("codex", "ERROR: stream error", returncode=1)
        breaker.record_verified("codex")
        self.assertTrue(breaker.allow("codex")[0])
