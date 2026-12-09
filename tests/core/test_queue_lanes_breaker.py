import datetime as dt
import os
import unittest

from _base import CoreCase
from core.breaker import Breaker
from core.lanes import open_lanes, resource_hold
from core.ticketqueue import TicketQueue


class QueueTests(CoreCase):
    def test_claim_is_fifo_and_respects_lanes(self):
        q = TicketQueue(self.cfg.state_dir)
        a = q.create("a", lane="x")
        b = q.create("b", lane="y")
        self.assertEqual(q.claim_next({"y"})["id"], b["id"])
        self.assertEqual(q.claim_next({"x", "y"})["id"], a["id"])
        self.assertIsNone(q.claim_next({"x", "y"}))

    def test_transition_checks_expected_state(self):
        q = TicketQueue(self.cfg.state_dir)
        t = q.create("a")
        with self.assertRaises(RuntimeError):
            q.transition(t["id"], "done", expect=("running",))

    def test_bad_ticket_id_rejected(self):
        with self.assertRaises(ValueError):
            TicketQueue(self.cfg.state_dir).get("../../etc/passwd")


class LaneTests(CoreCase):
    def test_caps(self):
        lanes = {"codex": {"cap": 2}, "claude": {"cap": 1}}
        running = [{"lane": "codex"}, {"lane": "claude"}]
        self.assertEqual(open_lanes(lanes, running, 4), {"codex", "default"})
        self.assertEqual(open_lanes(lanes, running * 2, 4), set())

    def test_swap_is_hint_only_unless_configured(self):
        os.environ["AGENTOS_FAKE_SWAP_MB"] = "7000"
        self.assertIsNone(resource_hold({"max_swap_mb": 3072}))
        self.assertIn("swap", resource_hold({"max_swap_mb": 3072, "swap_is_gate": True}))

    def test_load_and_disk_holds(self):
        cfg = {"pressure_hold_level": 2, "max_load": 12, "min_free_disk_gb": 50}
        os.environ["AGENTOS_FAKE_LOAD"] = "13.5"
        self.assertIn("load", resource_hold(cfg))
        os.environ["AGENTOS_FAKE_LOAD"] = "7"
        os.environ["AGENTOS_FAKE_DISK_GB"] = "40"
        self.assertIn("free disk", resource_hold(cfg))
        os.environ["AGENTOS_FAKE_DISK_GB"] = "80"
        self.assertIsNone(resource_hold(cfg))

    def test_pressure_warn_holds_and_override_skips(self):
        os.environ["AGENTOS_FAKE_PRESSURE"] = "warn"
        self.assertIn("pressure", resource_hold({}))
        os.environ["AGENTOS_IGNORE_RESOURCE_HOLD"] = "1"
        self.assertIsNone(resource_hold({}))

    def test_pressure_hold(self):
        os.environ["AGENTOS_FAKE_PRESSURE"] = "critical"
        self.assertEqual(resource_hold({}), "memory pressure level 4")


class BreakerTests(CoreCase):
    def test_provider_log_replay_trips_only_on_error_lines(self):
        br = Breaker(self.cfg.state_dir)
        t0 = dt.datetime(2026, 1, 1, 9, 0).astimezone()
        samples = [
            "Run summary: provider had no 429 errors.\n",
            "ERROR: unexpected status 503 from provider\n",
            "ERROR: stream error: connection reset\n",
            "AGY_ERROR: upstream unavailable\n",
        ]
        self.assertIsNone(br.record_provider_log("codex", samples[0], t0))
        self.assertEqual(br.state("codex")["consecutive_failures"], 0)
        for sample in samples[1:]:
            br.record_provider_log("codex", sample, t0)
        self.assertEqual(br.state("codex")["state"], "open")
        self.assertFalse(br.allow("codex", t0)[0])

    def test_provider_log_replay_ignores_unrelated_lines(self):
        br = Breaker(self.cfg.state_dir)
        for sample in (
            "ERROR: missing source file\n",
            "The provider returned status 503 in an old incident report.\n",
            "HTTP 429 is documented as a possible response.\n",
        ):
            self.assertIsNone(br.record_provider_log("codex", sample))
        self.assertEqual(br.state("codex")["consecutive_failures"], 0)

    def test_opens_after_three_failures_and_probes_once(self):
        br = Breaker(self.cfg.state_dir)
        t0 = dt.datetime(2026, 1, 1, 9, 0).astimezone()
        for _ in range(3):
            self.assertTrue(br.allow("codex", t0)[0])
            br.record("codex", "failed", t0)
        self.assertFalse(br.allow("codex", t0)[0])
        later = t0 + dt.timedelta(hours=1)
        self.assertEqual(br.allow("codex", later), (True, "half_open probe"))
        self.assertFalse(br.allow("codex", later)[0])  # only one probe
        br.record("codex", "failed", later)
        s = br.state("codex")
        self.assertEqual(s["state"], "open")
        self.assertEqual(s["trips"], 2)
        much_later = later + dt.timedelta(hours=2)
        self.assertTrue(br.allow("codex", much_later)[0])
        br.record("codex", "verified", much_later)
        self.assertEqual(br.state("codex")["state"], "closed")

    def test_verified_resets_count_and_neutral_does_not_trip(self):
        br = Breaker(self.cfg.state_dir)
        br.record("l", "failed")
        br.record("l", "failed")
        br.record("l", "verified")
        br.record("l", "neutral")
        br.record("l", "failed")
        self.assertEqual(br.state("l")["state"], "closed")

    def test_disabled_switch(self):
        br = Breaker(self.cfg.state_dir)
        for _ in range(3):
            br.record("l", "failed")
        (br.dir / "DISABLED").write_text("")
        self.assertTrue(br.allow("l")[0])


if __name__ == "__main__":
    unittest.main()
