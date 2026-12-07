"""Malformed dispatch/breaker.json silently disabled the outage breaker (Dec 7 2026).

Before: a breaker.json that was a list, null, or held a non-object provider entry made
allow(), is_open() and record_failure() raise AttributeError (a null open_until raised
TypeError). dispatch_pass caught each one as breaker-error and launched anyway, and because
record_failure() raised before _save(), the bad file was never rewritten. A real Codex
outage then could never open the breaker again.
Guard: _load() drops malformed parts, numeric reads tolerate bad values, and the next
failure rewrites clean state so the breaker trips again.
"""
import json
import time
from _rt import Base
import lane_breaker

BAD_FILES = [
    "[]",
    "null",
    '"open"',
    '{"codex": "open"}',
    '{"codex": {"state": "open", "open_until": null}}',
    '{"codex": {"state": "half-open", "probe": "T-1", "fails": "x", "backoff": null, "trips": "?"}}',
]


class LaneBreakerMalformedState(Base):
    def _write(self, text):
        p = self.queue / "dispatch" / "breaker.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def test_bad_state_never_raises(self):
        for text in BAD_FILES:
            with self.subTest(state=text):
                self._write(text)
                lane_breaker.is_open(self.queue, "codex")
                lane_breaker.allow(self.queue, "codex", task="T-9001")
                lane_breaker.release_probe(self.queue, "codex", task="T-9001")
                self._write(text)
                lane_breaker.record_failure(self.queue, "codex", "outage", task="T-9002")
                self._write(text)
                lane_breaker.record_success(self.queue, "codex", task="T-9003")

    def test_breaker_still_trips_after_bad_state(self):
        for text in BAD_FILES:
            with self.subTest(state=text):
                p = self._write(text)
                t0 = time.time()
                for i in range(lane_breaker.FAILS_TO_OPEN):
                    lane_breaker.record_failure(self.queue, "codex", "outage", task=f"T-910{i}", now=t0 + i)
                ok, why = lane_breaker.allow(self.queue, "codex", task="T-9110", now=t0 + 10)
                self.assertFalse(ok, f"breaker must open after real failures, state was {text}")
                self.assertIn("breaker open", why)
                data = json.loads(p.read_text())
                self.assertIsInstance(data, dict)
                self.assertEqual(data["codex"]["state"], "open")

    def test_good_state_unchanged(self):
        t0 = time.time()
        lane_breaker.record_failure(self.queue, "codex", "quota", reset_ts=t0 + 600, task="T-9200", now=t0)
        self.assertFalse(lane_breaker.allow(self.queue, "codex", now=t0 + 1)[0])
        self.assertTrue(lane_breaker.is_open(self.queue, "codex", now=t0 + 1)[0])
        self.assertTrue(lane_breaker.allow(self.queue, "agy", now=t0 + 1)[0])


if __name__ == "__main__":
    import unittest
    unittest.main()
