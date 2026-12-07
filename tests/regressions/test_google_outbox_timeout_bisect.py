"""Incident R3 (Nov 23 2026): from 12:43 ET every Google outbox flush timed out after 900 s. The code
backend reset batch_cap to MAX_OPS each flush, so the timeout never bisected the batch, the solo-op
poison quarantine never engaged, and attempts never rose. Fix: halve on timeout for both backends,
quarantine solo timeouts on the code backend too, and default the code writer timeout to 180 s."""
import json
import os
import subprocess
from _rt import Base
import google_outbox as go


class TimeoutBisect(Base):
    def setUp(self):
        super().setUp()
        self._env = os.environ.pop("GOOGLE_OUTBOX_BACKEND", None)
        self._code = go.run_code

    def tearDown(self):
        go.run_code = self._code
        if self._env is not None:
            os.environ["GOOGLE_OUTBOX_BACKEND"] = self._env
        super().tearDown()

    def test_default_code_timeout_is_bounded(self):
        # t1169u: 300 s (writer budget 260 s, then 'deferred'); never the 900 s that hid a hung writer (R3).
        if "GOOGLE_OUTBOX_CODE_TIMEOUT_SEC" not in os.environ:
            self.assertEqual(go.CODE_TIMEOUT_SEC, 300)
            self.assertLess(go.CODE_TIMEOUT_SEC, 900)

    def test_poison_op_is_isolated_and_rest_drain(self):
        for i in range(4):
            go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": f"S{i}", "range": "L!A1",
                                    "values": [[f"v{i}"]], "key": f"k{i}"})
        poison = go.pending(self.queue)[0]["id"]
        sizes = []

        def fake(ops, queue):
            sizes.append(len(ops))
            if any(o["id"] == poison for o in ops):
                raise subprocess.TimeoutExpired(["node", "sheets_code_writer.mjs"], 180)
            return json.dumps({"results": [{"id": o["id"], "ok": True, "detail": "read back matched",
                                            "headers": [], "read_back": [o["values"][0][0]]} for o in ops]})
        go.run_code = fake
        for _ in range(10):
            out = go.flush(self.queue, force=True)
            if out.get("action") in ("empty", "all-failed"):
                break
        left = go.pending(self.queue)
        self.assertEqual([o["id"] for o in left], [poison], (sizes, left))
        self.assertGreaterEqual(int(left[0].get("sig_fails") or 0), go.POISON_AFTER)
        self.assertEqual(sizes[:3], [4, 2, 1], sizes)  # bisected down to a solo batch
        self.assertIn(1, sizes[3:])


if __name__ == "__main__":
    import unittest
    unittest.main()
