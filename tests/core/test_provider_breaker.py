import datetime as dt
import unittest

from _base import CoreCase
from core.provider_breaker import ProviderBreaker, classify_log


class ProviderLogReplayTests(unittest.TestCase):
    def test_real_outage_lines_classify(self):
        samples = [
            "ERROR: unexpected status 503 from provider",
            "ERROR: stream error: connection reset",
            "ERROR: Could not resolve host api.example.test",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertEqual(classify_log(sample, 15), "outage")

    def test_quota_line_and_narrative_are_distinguished(self):
        self.assertEqual(classify_log("ERROR: You've hit your usage limit. Try later."), "quota")
        self.assertIsNone(classify_log("The report mentions a 503 outage and usage limit."))

    def test_slow_outage_is_ignored(self):
        self.assertIsNone(classify_log("ERROR: unexpected status 503", 181))


class ProviderBreakerTests(CoreCase):
    def test_replay_opens_then_allows_one_probe(self):
        breaker = ProviderBreaker(self.cfg.state_dir)
        start = dt.datetime(2026, 12, 10, 9, 0).astimezone()
        for offset in range(3):
            state = breaker.record("codex", "outage", start + dt.timedelta(seconds=offset))
        self.assertEqual(state["state"], "open")
        self.assertFalse(breaker.allow("codex", start + dt.timedelta(seconds=4))[0])
        probe_at = start + dt.timedelta(seconds=302)
        self.assertEqual(breaker.allow("codex", probe_at), (True, "half_open probe"))
        self.assertFalse(breaker.allow("codex", probe_at)[0])
        breaker.record("codex", "verified", probe_at)
        self.assertEqual(breaker.state("codex")["state"], "closed")

    def test_quota_opens_immediately_and_disabled_switch_allows(self):
        breaker = ProviderBreaker(self.cfg.state_dir)
        now = dt.datetime(2026, 12, 10, 9, 0).astimezone()
        self.assertEqual(breaker.record("agy", "quota", now)["state"], "open")
        (breaker.dir / "DISABLED").write_text("")
        self.assertTrue(breaker.allow("agy", now)[0])


if __name__ == "__main__":
    unittest.main()
