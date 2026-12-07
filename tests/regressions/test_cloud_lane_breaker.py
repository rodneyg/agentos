"""Follow-up to fault injection (Nov 21 2026): the cloud lane used `codex cloud exec`
but was not mapped or gated by lane_breaker, so a Codex outage still launched cloud jobs.
Guard: provider_for_lane("cloud") is codex; an open outage breaker holds cloud launches
without using CODEX_QUOTA.txt; classify() reads the cloud ticket's codex.log.
"""
import time
from _rt import Base, dispatch_harness, make_task, events_named, run
import lane_breaker


class CloudLaneBreaker(Base):
    def test_cloud_maps_to_codex_and_classifies_outage(self):
        self.assertEqual(lane_breaker.provider_for_lane("cloud"), "codex")
        d = make_task(self.home, "T-8801", "cloud-fail", lane="cloud", result="STATUS: FAILED\n")
        (d / "codex.log").write_text("ERROR: unexpected status 500 Internal Server Error\n")
        hit = lane_breaker.classify(d, "cloud", "FAILED", 20)
        self.assertIsNotNone(hit)
        self.assertEqual(hit[:2], ("codex", "outage"))

    def test_open_breaker_holds_cloud_launch(self):
        t0 = time.time()
        for i in range(3):
            lane_breaker.record_failure(self.queue, "codex", "outage", task=f"T-880{i}", now=t0 + i)
        self.assertFalse(lane_breaker.allow(self.queue, "codex", now=t0 + 10)[0])
        make_task(self.queue / "ready", "T-8810", "cloud-next", lane="cloud")
        make_task(self.queue / "ready", "T-8811", "headless-next", lane="headless")
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        # Isolate this test from a leftover CODEX_QUOTA.txt in the temp queue.
        (self.queue / "CODEX_QUOTA.txt").unlink(missing_ok=True)
        mod.dispatch()
        self.assertEqual(launched, [], "neither cloud nor headless may launch into an open Codex breaker")
        holds = events_named(events, "dispatch-breaker-hold")
        self.assertTrue(holds, "expected a breaker-hold event")

    def test_closed_breaker_allows_cloud(self):
        make_task(self.queue / "ready", "T-8820", "cloud-ok", lane="cloud")
        (self.queue / "CODEX_QUOTA.txt").unlink(missing_ok=True)
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        mod.dispatch()
        self.assertEqual(launched, [("T-8820", "T-8820-cloud-ok", "cloud.sh")])


if __name__ == "__main__":
    run()
