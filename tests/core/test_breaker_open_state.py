import datetime as dt
import json
import unittest

from _base import CoreCase
from core.breaker import Breaker


class BreakerOpenStateTests(CoreCase):
    def test_open_state_without_retry_after_fails_closed(self):
        breaker = Breaker(self.cfg.state_dir)
        breaker._p("codex").write_text(json.dumps({"state": "open", "trips": 1}))

        allowed, reason = breaker.allow("codex", dt.datetime(2026, 12, 15, 12, 0).astimezone())

        self.assertFalse(allowed)
        self.assertEqual(reason, "open state missing retry_after")
        self.assertEqual(breaker.state("codex")["state"], "open")


if __name__ == "__main__":
    unittest.main()
