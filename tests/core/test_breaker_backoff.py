"""Breaker paths not covered by test_queue_lanes_breaker.py.

Covers: cooldown doubling and the max cap, a neutral half-open probe, a verified outcome
resetting the backoff, unreadable state files, lane isolation, and the DISABLED switch
leaving recorded state alone. All offline, no clock reads (every call passes `now`).
"""
import datetime as dt
import json
import unittest

from _base import CoreCase
from core import util
from core.breaker import Breaker

T0 = dt.datetime(2026, 1, 1, 9, 0).astimezone()
BASE = 60
MAX = 200


def secs(n):
    return dt.timedelta(seconds=n)


class BreakerBackoffTests(CoreCase):
    def setUp(self):
        super().setUp()
        self.br = Breaker(self.cfg.state_dir, fails_to_open=2, base_cooldown=BASE, max_cooldown=MAX)

    def trip_open(self, lane, now):
        for _ in range(self.br.fails_to_open):
            self.br.record(lane, "failed", now)
        return self.br.state(lane)

    def cooldown(self, lane, now):
        return (util.parse_iso(self.br.state(lane)["retry_after"]) - now).total_seconds()

    def test_cooldown_doubles_per_trip_and_caps_at_max(self):
        now = T0
        self.trip_open("l", now)
        seen = [self.cooldown("l", now)]
        for _ in range(3):
            now = util.parse_iso(self.br.state("l")["retry_after"])
            self.assertEqual(self.br.allow("l", now), (True, "half_open probe"))
            self.br.record("l", "failed", now)  # failed probe re-trips
            seen.append(self.cooldown("l", now))
        self.assertEqual(seen, [60, 120, 200, 200])
        self.assertEqual(self.br.state("l")["trips"], 4)

    def test_open_lane_blocks_until_exactly_retry_after(self):
        self.trip_open("l", T0)
        ok, why = self.br.allow("l", T0 + secs(BASE - 1))
        self.assertFalse(ok)
        self.assertTrue(why.startswith("open until "))
        self.assertEqual(self.br.allow("l", T0 + secs(BASE)), (True, "half_open probe"))

    def test_neutral_probe_reopens_for_base_cooldown_without_extra_trip(self):
        self.trip_open("l", T0)
        now = T0 + secs(BASE)
        self.br.allow("l", now)
        self.br.record("l", "failed", now)  # trips=2, cooldown 120
        now = now + secs(120)
        self.assertTrue(self.br.allow("l", now)[0])
        s = self.br.record("l", "neutral", now)
        self.assertEqual((s["state"], s["trips"]), ("open", 2))
        self.assertEqual(self.cooldown("l", now), BASE)  # base, not the doubled 240
        self.assertFalse(self.br.allow("l", now + secs(BASE - 1))[0])
        self.assertTrue(self.br.allow("l", now + secs(BASE))[0])

    def test_neutral_while_closed_changes_nothing(self):
        self.br.record("l", "failed", T0)
        s = self.br.record("l", "neutral", T0)
        self.assertEqual((s["state"], s["consecutive_failures"], s["trips"]), ("closed", 1, 0))
        self.assertNotIn("retry_after", s)

    def test_verified_probe_resets_backoff_to_base(self):
        now = T0
        self.trip_open("l", now)
        now += secs(BASE)
        self.br.allow("l", now)
        self.br.record("l", "failed", now)  # trips=2
        now += secs(2 * BASE)
        self.br.allow("l", now)
        s = self.br.record("l", "verified", now)
        self.assertEqual((s["state"], s["trips"], s["consecutive_failures"]), ("closed", 0, 0))
        self.assertNotIn("retry_after", s)
        self.trip_open("l", now)
        self.assertEqual(self.cooldown("l", now), BASE)

    def test_lanes_are_isolated(self):
        self.trip_open("codex", T0)
        self.assertFalse(self.br.allow("codex", T0)[0])
        self.assertEqual(self.br.allow("claude", T0), (True, "closed"))
        self.assertEqual(self.br.state("claude")["consecutive_failures"], 0)

    def test_corrupt_or_non_dict_state_reads_as_closed(self):
        for raw in ("{not json", json.dumps(["open"]), ""):
            self.br._p("l").write_text(raw)
            s = self.br.state("l")
            self.assertEqual((s["state"], s["consecutive_failures"], s["trips"]), ("closed", 0, 0), raw)
            self.assertEqual(self.br.allow("l", T0), (True, "closed"))
        self.br.record("l", "failed", T0)  # recovers by overwriting with a valid dict
        self.assertEqual(json.loads(self.br._p("l").read_text())["consecutive_failures"], 1)

    def test_state_persists_across_instances(self):
        self.trip_open("l", T0)
        other = Breaker(self.cfg.state_dir, fails_to_open=2, base_cooldown=BASE, max_cooldown=MAX)
        self.assertFalse(other.allow("l", T0)[0])

    def test_disabled_switch_allows_without_touching_state(self):
        self.trip_open("l", T0)
        before = self.br._p("l").read_text()
        (self.br.dir / "DISABLED").write_text("")
        self.assertEqual(self.br.allow("l", T0), (True, "breaker disabled"))
        self.assertEqual(self.br._p("l").read_text(), before)
        (self.br.dir / "DISABLED").unlink()
        self.assertFalse(self.br.allow("l", T0)[0])


if __name__ == "__main__":
    unittest.main()
