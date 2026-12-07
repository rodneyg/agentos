"""t1169u (Nov 24 2026): Google sync stalled 12 h. Two production causes, both reproduced on the Mini:
1. Tasks!F (Status) has a strict ONE_OF_LIST validation ('In Progress'); the writer pasted 'In progress',
   Sheets rejected it, and the whole 20-row op failed read-back. coalesce_pending rebuilt that op with
   attempts=0 and the same id every flush, so it headed every batch forever (source grew '(coalesced)' x400).
2. One 20-row Tasks op takes ~106 s in the editor, so a 2-op call passed the 180 s timeout; the parent
   killed the writer and lost every result (TimeoutExpired).
Fixes: canonical Status, failure history survives coalescing, failed ops sort last with per-op backoff,
partial landings split out only the rejected cells, exhausted ops go to a quarantine file, and the
writer reports 'deferred' for ops it has no budget for instead of being killed."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from _rt import Base
import google_outbox as go

REPO = Path(__file__).resolve().parents[2]


def bulk(tid, status="Done", notes="", key=None):
    return {"kind": "sheet_bulk_update_by_key", "spreadsheet_id": go.BOARD_ID, "tab": "Tasks", "key_header": "ID",
            "fields": ["Status", "Notes"], "rows": [[tid, status, notes]], "key": key or f"task-drain:{tid}"}


def ok_all(ops):
    return json.dumps({"results": [{"id": o["id"], "ok": True, "detail": "read back matched", "headers": [],
                                    "read_back": []} for o in ops]})


class PoisonT1169u(Base):
    def setUp(self):
        super().setUp()
        self._code = go.run_code
        self._be = go.os.environ.pop("GOOGLE_OUTBOX_BACKEND", None)

    def tearDown(self):
        go.run_code = self._code
        if self._be is not None:
            go.os.environ["GOOGLE_OUTBOX_BACKEND"] = self._be
        super().tearDown()

    def test_canonical_status(self):
        self.assertEqual(go.canon_board_status("In progress"), "In Progress")
        self.assertEqual(go.canon_board_status("Blocked: not before 07:45 ET"), "Blocked")
        self.assertEqual(go.canon_board_status("Failed"), "Blocked")
        self.assertEqual(go.canon_board_status("Ready"), "Todo")
        self.assertEqual(go.canon_board_status("Done"), "Done")
        item = go.canon_board_item(bulk("T-1", "Blocked: waiting", ""))
        self.assertEqual(item["rows"][0][1:], ["Blocked", "Status detail: Blocked: waiting"])
        other = dict(bulk("T-1", "In progress"), spreadsheet_id="OTHER")
        self.assertEqual(go.canon_board_item(other)["rows"][0][1], "In progress")

    def test_run_code_sends_canonical_status_and_budget(self):
        seen = {}

        def fake_run(cmd, input=None, env=None, **k):
            seen["ops"] = json.loads(input)["ops"]
            seen["env"] = env
            return subprocess.CompletedProcess(cmd, 0, stdout=ok_all(seen["ops"]), stderr="")
        orig = go.subprocess.run
        go.subprocess.run = fake_run
        try:
            go.run_code([dict(bulk("T-9", "In progress"), id="x1")], self.queue, timeout=180)
        finally:
            go.subprocess.run = orig
        self.assertEqual(seen["ops"][0]["rows"][0][1], "In Progress")
        self.assertEqual(seen["env"]["GS_WRITER_BUDGET_MS"], "140000")
        self.assertLessEqual(int(seen["env"]["GS_WRITER_LOCK_WAIT_MS"]), 60000)

    def test_failure_history_survives_coalesce_and_source_does_not_grow(self):
        go.enqueue(self.queue, bulk("T-1")); go.enqueue(self.queue, bulk("T-2"))
        go.coalesce_pending(self.queue)
        ops = go.pending(self.queue)
        ops[0]["attempts"], ops[0]["last_error"] = 1, "read-back mismatch F4976"
        go._write_jsonl(self.queue / go.OUTBOX_REL, ops)
        go.enqueue(self.queue, bulk("T-3"))
        for _ in range(5):
            go.coalesce_pending(self.queue)
        (op,) = go.pending(self.queue)
        self.assertEqual(op["attempts"], 1, op)
        self.assertEqual(op["source"].count("(coalesced)"), 1, op["source"])

    def test_failed_op_sorts_behind_clean_op(self):
        a = dict(bulk("T-1"), queued_at=1, attempts=1, last_error="x")
        b = dict(bulk("T-2"), queued_at=2)
        self.assertLess(go.op_sort_key(b), go.op_sort_key(a))

    def test_partial_landing_splits_rejected_cell_then_quarantines(self):
        go.enqueue(self.queue, {"kind": "sheet_bulk_update_by_key", "spreadsheet_id": go.BOARD_ID, "tab": "Tasks",
                                "key_header": "ID", "fields": ["Status", "Notes"],
                                "rows": [["T-1", "Weird", "a"], ["T-2", "Done", "b"]], "key": "k"})

        def fake(ops, queue):
            res = []
            for o in ops:
                bad = [{"row_key": r[0], "field": "Status", "cell": "F2", "want": r[1], "got": ""}
                       for r in o["rows"] if r[1] == "Weird"]
                res.append({"id": o["id"], "ok": not bad, "detail": "read-back mismatch" if bad else "matched",
                            "headers": [], "read_back": [], "bad_cells": bad, "landed_cells": 3})
            return json.dumps({"results": res})
        go.run_code = fake
        out = go.flush(self.queue, force=True)
        self.assertEqual(out["done"], 1, out)
        (residual,) = go.pending(self.queue)
        self.assertEqual(residual["rows"], [["T-1", "Weird", ""]])
        self.assertEqual(residual["attempts"], 1)
        go.enqueue(self.queue, bulk("T-7", "Done", "fresh"))
        for _ in range(4):
            go.flush(self.queue, force=True)
        left = go.pending(self.queue)
        self.assertEqual([o["rows"] for o in left], [[["T-1", "Weird", ""]]], left)  # T-7 landed, only the reject is parked
        self.assertTrue(left[0].get("quarantined_at"))
        q = [json.loads(l) for l in (self.queue / go.QUARANTINE_REL).read_text().splitlines()]
        self.assertEqual(len(q), 1, q)
        alerts = []
        go.check_alerts(self.queue, alert_fn=lambda q_, k, r: alerts.append(r), clear_fn=lambda *a: None)
        self.assertTrue(alerts and "parked" in alerts[0], alerts)

    def test_one_bad_op_never_blocks_the_rest(self):
        for i in range(4):
            go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": f"S{i}", "range": "L!A1",
                                    "values": [[f"v{i}"]], "key": f"k{i}"})
        poison = go.pending(self.queue)[0]["id"]

        def fake(ops, queue):
            return json.dumps({"results": [{"id": o["id"], "ok": o["id"] != poison, "detail": "read-back mismatch A1"
                                            if o["id"] == poison else "matched", "headers": [], "read_back": []} for o in ops]})
        go.run_code = fake
        st = go.load_state(self.queue); st["batch_cap"] = 1; go.save_state(self.queue, st)
        landed = []
        for _ in range(4):
            out = go.flush(self.queue, force=True)
            landed.append(out.get("done"))
        self.assertEqual(sum(x or 0 for x in landed), 3, landed)  # rest drained while poison backs off

    def test_deferred_does_not_burn_attempts(self):
        go.enqueue(self.queue, bulk("T-1"))
        go.run_code = lambda ops, queue: json.dumps({"results": [{"id": o["id"], "ok": False, "detail": "deferred: writer budget",
                                                                  "headers": [], "read_back": []} for o in ops]})
        go.flush(self.queue, force=True)
        (op,) = go.pending(self.queue)
        self.assertEqual(int(op.get("attempts") or 0), 0)
        self.assertFalse(op.get("retry_after"))

    def test_exhausted_op_is_parked_and_never_absorbs_new_rows(self):
        go.enqueue(self.queue, bulk("T-1"))
        ops = go.pending(self.queue)
        go._write_jsonl(self.queue / go.OUTBOX_REL, [dict(ops[0], attempts=go.MAX_ATTEMPTS, last_error="missing header X")])
        go.enqueue(self.queue, bulk("T-2"))
        sent = []

        def fake(ops, queue):
            sent.extend(o["id"] for o in ops)
            return ok_all(ops)
        go.run_code = fake
        go.flush(self.queue, force=True)
        left = go.pending(self.queue)
        self.assertEqual([o["rows"][0][0] for o in left], ["T-1"], left)  # parked op kept, T-2 landed separately
        self.assertTrue(left[0].get("quarantined_at"))
        self.assertTrue((self.queue / go.QUARANTINE_REL).exists())

    def test_js_writer_budget(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        r = subprocess.run([node, str(REPO / "tests/regressions/js/writer_budget.test.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
