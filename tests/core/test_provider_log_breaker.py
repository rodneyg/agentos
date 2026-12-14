import datetime as dt

from _base import CoreCase
from core.breaker import Breaker, classify_log_text


class ProviderLogBreakerTests(CoreCase):
    def test_replays_three_sanitized_outage_samples_and_holds_provider(self):
        br = Breaker(self.cfg.state_dir)
        start = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone.utc)
        samples = [
            "ERROR: unexpected status 503 from provider",
            "ERROR: stream error while reading response",
            "ERROR: Connection reset by peer",
        ]
        for index, sample in enumerate(samples):
            state = br.replay_log("headless", "FAILED", sample, 12, start + dt.timedelta(seconds=index))
        self.assertEqual(state["state"], "open")
        self.assertFalse(br.allow("codex", start)[0])

    def test_quota_sample_uses_named_reset_without_exposing_log(self):
        now = dt.datetime(2026, 12, 14, 8, 0, tzinfo=dt.timezone(dt.timedelta(hours=-5)))
        sample = "ERROR: You've hit your usage limit. Try again at Dec 14th, 2026 4:30 PM"
        classified = classify_log_text("headless", "FAILED", sample, 5)
        self.assertEqual(classified[:2], ("codex", "quota"))
        br = Breaker(self.cfg.state_dir)
        state = br.replay_log("headless", "FAILED", sample, 5, now)
        self.assertEqual(state["state"], "open")
        self.assertEqual(state["retry_after"], "2026-12-14T16:30:00-05:00")
        self.assertNotIn("usage limit", str(state.get("last_log_failure")))

    def test_narrative_mention_success_and_slow_failure_are_ignored(self):
        self.assertIsNone(classify_log_text("headless", "FAILED", "Notes: a breaker handles status 503."))
        self.assertIsNone(classify_log_text("headless", "SUCCESS", "ERROR: unexpected status 503"))
        self.assertIsNone(classify_log_text("headless", "FAILED", "ERROR: unexpected status 503", 181))

    def test_gemini_provider_error_is_classified(self):
        self.assertEqual(classify_log_text("gemini", "FAILED", "AGY_ERROR: provider unavailable", 3)[:2],
                         ("agy", "outage"))


if __name__ == "__main__":
    import unittest
    unittest.main()
