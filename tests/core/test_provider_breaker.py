import datetime as dt
import unittest
from pathlib import Path

from _base import CoreCase
from core.provider_breaker import ProviderBreaker, classify_log, is_provider_failure
from core.ticketqueue import TicketQueue
from core import dispatch


class ProviderLogReplayTests(CoreCase):
    def test_sample_logs_classify_only_provider_failures(self):
        samples = [
            "2026-12-08 ERROR Claude API Error: usage limit reached",
            "runner failed: Resource_Exhausted quota exceeded",
            "ticket failed verification: missing RESULT.json",
            "user text: the provider was great today",
            "upstream timeout while connecting to model API",
        ]
        matches = classify_log(samples)
        self.assertEqual(len(matches), 3)
        self.assertTrue(is_provider_failure(matches[0]))
        self.assertFalse(is_provider_failure(samples[2]))
        self.assertFalse(is_provider_failure(samples[3]))

    def test_trip_cooldown_half_open_and_success_reset(self):
        br = ProviderBreaker(self.cfg.state_dir, failures_to_open=2, base_cooldown=10, max_cooldown=40)
        now = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.timezone.utc)
        br.record_log("mock", "Claude API Error: overloaded", now)
        br.record_log("mock", "ordinary task failed", now)
        state = br.record_log("mock", "provider unavailable", now)
        self.assertEqual(state["state"], "open")
        self.assertFalse(br.allow("mock", now)[0])
        allowed, reason = br.allow("mock", now + dt.timedelta(seconds=11))
        self.assertTrue(allowed)
        self.assertEqual(reason, "half_open probe")
        self.assertFalse(br.allow("mock", now + dt.timedelta(seconds=12))[0])
        br.record("mock", "verified", now + dt.timedelta(seconds=13))
        self.assertEqual(br.state("mock")["state"], "closed")

    def test_dispatch_provider_hold_is_the_reason_lane_was_not_run(self):
        q = TicketQueue(self.cfg.state_dir)
        q.create("first", lane="default")
        q.create("second", lane="default")
        br = ProviderBreaker(self.cfg.state_dir, failures_to_open=1, base_cooldown=3600)
        self.cfg.raw["provider_breaker"] = {"failures_to_open": 1}
        called = []
        def outage(*args):
            called.append(args)
            args[2].joinpath("runner.log").write_text("runner unavailable\n")
            return {"runner": "mock", "returncode": 1}
        first = dispatch.run_once(self.cfg, self.pack, outage)
        self.assertEqual(first["action"], "ran")
        self.assertEqual(br.state("mock")["state"], "open")
        second = dispatch.run_once(self.cfg, self.pack, outage)
        self.assertEqual(second["action"], "idle")
        self.assertEqual(len(called), 1)
        self.assertIn("provider mock", second["skipped_lanes"]["default"])
        self.assertEqual(br.state("mock")["state"], "open")


if __name__ == "__main__":
    unittest.main()
