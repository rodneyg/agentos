#!/usr/bin/env python3
"""maybe_run must promote staged next-queue tickets into ready."""
from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import overnight_topup as ot  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))


class PromoteStagedTests(unittest.TestCase):
    def test_skipped_when_dry_or_empty(self):
        logs = []
        r = ot.promote_staged(Path("/tmp"), lambda *a: logs.append(a), True, staged=[{"id": "T-1"}])
        self.assertTrue(r["skipped"])
        r2 = ot.promote_staged(Path("/tmp"), lambda *a: logs.append(a), False, staged=[])
        self.assertTrue(r2["skipped"])

    def test_calls_promote_and_records_count(self):
        logs = []
        called = {}

        class Fake:
            @staticmethod
            def promote(queue, log=None):
                called["queue"] = queue
                log("watchdog", "dispatch-promote-summary", "promoted=4")
                return {"promoted": 4, "skipped_lint": 1}

        import sys as _sys
        _sys.modules["promote_next_queue"] = Fake()
        try:
            with tempfile.TemporaryDirectory() as td:
                q = Path(td)
                r = ot.promote_staged(q, lambda *a: logs.append(a), False, staged=[{"id": "T-9"}])
        finally:
            _sys.modules.pop("promote_next_queue", None)
            # restore real module if needed on Mini
            try:
                import promote_next_queue  # noqa: F401
            except Exception:
                pass
        self.assertEqual(r["promoted"], 4)
        self.assertTrue(any(e[1] == "overnight-topup-promoted" for e in logs))


if __name__ == "__main__":
    unittest.main()
