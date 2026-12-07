#!/usr/bin/env python3
"""Regression (t1140u part 7, Nov 22 2026): overlap handling must not drop on_done hooks or build oversize parts.

The Nov 21 8:30 PM overlap fix rejoined every contiguous anchor row into one renamed range. That dropped the
per-range on_done row hashes (landed rows were re-enqueued forever) and could produce a single part over
MAX_CELLS. Non-overlapping ranges must now pass through unchanged; true overlaps still merge (later wins)
but keep every source range's hook and split at MAX_CELLS.
"""
from _rt import Base, run
import google_outbox as go


class OverlapHooks(Base):
    def test_non_overlapping_rows_keep_ranges_and_hooks(self):
        out = go._explode_overlaps([{"range": f"Log!A{i}", "values": [[f"v{i}"]]} for i in range(1, 6)])
        self.assertEqual([p["range"] for p in out], [f"Log!A{i}" for i in range(1, 6)])

    def test_true_overlap_merges_later_wins_and_keeps_all_sources(self):
        out = go._explode_overlaps([{"range": "Log!A10", "values": [["a"], ["b"], ["c"]]},
                                    {"range": "Log!A12", "values": [["LATER"], ["d"]]}])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["range"], "Log!A10")
        self.assertEqual(out[0]["values"], [["a"], ["b"], ["LATER"], ["d"]])
        self.assertEqual(set(out[0]["_src"]), {"Log!A10", "Log!A12"})

    def test_overlap_run_splits_at_max_cells(self):
        big = [["x"] * 10 for _ in range(200)]
        out = go._explode_overlaps([{"range": "Log!A1", "values": big}, {"range": "Log!A150", "values": big}], 1000)
        self.assertGreaterEqual(len(out), 2)
        self.assertTrue(all(sum(len(r) for r in p["values"]) <= 1000 for p in out))
        self.assertEqual(sum(len(p["values"]) for p in out), 349)

    def test_coalesced_overlap_keeps_hooks_so_rows_do_not_requeue(self):
        for i, (rng, vals) in enumerate((("Log!A10", [["a"], ["b"], ["c"]]), ("Log!A12", [["z"]]))):
            go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": rng, "values": vals,
                                    "key": f"distribution-log:Log:{i}",
                                    "on_done": {"state_key": "distribution-log:Log", "state": {str(i): "h"}}},
                       now=1000.0 + i)
        go.coalesce_pending(self.queue)
        pending = go.pending(self.queue)
        self.assertEqual(len(pending), 1)
        self.assertEqual(set((pending[0].get("on_done") or {}).get("state") or {}), {"0", "1"})
        self.assertNotIn("_src", str(pending[0].get("ranges")))


if __name__ == "__main__":
    run()
