"""Nov 24 2026: repair Google Sheets range-mismatch guard, Needs Rodney status mapping,
residual isolation, and superseded quarantine reconciliation."""
import json
import shutil
import subprocess
from pathlib import Path
from _rt import Base, run
import google_outbox as go

REPO = Path(__file__).resolve().parents[2]


class GoogleOutboxRangeQuarantine1124(Base):
    def setUp(self):
        super().setUp()
        self._code = go.run_code

    def tearDown(self):
        go.run_code = self._code
        super().tearDown()

    def test_js_single_col_clamped_clear_and_strict_goto_guard(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        if not Path(node).exists():
            self.skipTest("node missing")
        writer = REPO / "tools" / "sheets_code_writer.mjs"
        js = f"""
import * as m from {json.dumps(str(writer))};
function fakePage(shown) {{
  return {{ locator: () => ({{ click: async () => {{}}, fill: async () => {{}}, press: async () => {{}}, inputValue: async () => shown }}), waitForTimeout: async () => {{}} }};
}}
let fails = 0;
if (!m.clampedClearOk('A1997:A2002', 'A1997')) {{ fails++; console.error('single-col last-row clamped clear must pass'); }}
if (m.clampedClearOk('A1974:M2002', 'A1974')) {{ fails++; console.error('multi-col collapsed to single cell must fail'); }}
let threwPartial = false;
await m.gotoRange(fakePage('A1'), "'Log'!A1:M10").catch(() => {{ threwPartial = true; }});
if (!threwPartial) {{ fails++; console.error('partial selection A1 for A1:M10 must throw'); }}
let threwWide = false;
await m.gotoRange(fakePage('A1:M10'), "'Log'!A1").catch(() => {{ threwWide = true; }});
if (!threwWide) {{ fails++; console.error('wide selection A1:M10 for A1 must throw'); }}
process.exit(fails ? 1 : 0);
"""
        r = subprocess.run([node, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_needs_rodney_maps_to_blocked_preserving_detail(self):
        self.assertEqual(go.canon_board_status("Needs Rodney - Touch ID on Mini"), "Blocked")
        self.assertEqual(go.canon_board_status("Waiting on review"), "Blocked")
        op = {
            "kind": "sheet_bulk_update_by_key",
            "spreadsheet_id": go.BOARD_ID,
            "tab": "Tasks",
            "key_header": "ID",
            "fields": ["Status", "Notes"],
            "rows": [["SAF-161", "Needs Rodney - Touch ID on Mini", ""]],
        }
        canon = go.canon_board_item(op)
        self.assertEqual(canon["rows"][0][1:], ["Blocked", "Status detail: Needs Rodney - Touch ID on Mini"])

    def test_residual_not_merged_with_fresh_bulk_ops(self):
        go.enqueue(self.queue, {
            "kind": "sheet_bulk_update_by_key", "spreadsheet_id": go.BOARD_ID, "tab": "Tasks",
            "key_header": "ID", "fields": ["Status", "Notes"],
            "rows": [["SAF-BAD", "Weird", ""], ["T-GOOD", "Done", "ok"]], "key": "k1",
        }, now=1000.0)
        def fake(ops, queue):
            res = []
            for o in ops:
                bad = [{"row_key": r[0], "field": "Status", "cell": "F2", "want": r[1], "got": "Blocked"}
                       for r in o["rows"] if r[1] == "Weird"]
                res.append({"id": o["id"], "ok": not bad, "detail": "read-back mismatch" if bad else "matched",
                            "headers": [], "read_back": [], "bad_cells": bad, "landed_cells": 2})
            return json.dumps({"results": res})
        go.run_code = fake
        go.flush(self.queue, force=True, now=1001.0)
        go.enqueue(self.queue, {
            "kind": "sheet_bulk_update_by_key", "spreadsheet_id": go.BOARD_ID, "tab": "Tasks",
            "key_header": "ID", "fields": ["Status", "Notes"],
            "rows": [["T-FRESH", "Done", "clean"]], "key": "k2",
        }, now=1002.0)
        go.coalesce_pending(self.queue, now=1003.0)
        pending = go.pending(self.queue)
        self.assertEqual(len(pending), 2, pending)
        keys = sorted(o["key"] for o in pending)
        self.assertEqual(keys, ["k1:residual", "k2"])

    def test_superseded_quarantined_log_op_retires_and_clears_alert(self):
        old_op = go.enqueue(self.queue, {
            "kind": "sheet_values", "spreadsheet_id": "S1", "ranges": [{"range": "Log!A1974", "values": [["old"]]}],
            "key": "coalesced-values:Log:816e6399:0",
        }, now=1000.0)
        rows = [dict(old_op, attempts=go.MAX_ATTEMPTS, quarantined_at="2026-11-24 17:00 ET", last_error="name-box mismatch")]
        go._write_jsonl(self.queue / go.OUTBOX_REL, rows)
        go.enqueue(self.queue, {
            "kind": "sheet_values", "spreadsheet_id": "S1", "range": "Log!A1974", "values": [["new"]],
            "key": "distribution-log:Log:1974",
        }, now=2000.0)
        go.run_code = lambda ops, queue: json.dumps({"results": [{"id": o["id"], "ok": True, "detail": "matched", "headers": [], "read_back": ["new"]} for o in ops]})
        out = go.flush(self.queue, force=True, now=2001.0)
        self.assertEqual(out["done"], 1, out)
        self.assertEqual(out["reconciled"], 1, out)
        self.assertEqual(go.pending(self.queue), [])
        alert = go.check_alerts(self.queue, now=2002.0)
        self.assertFalse(alert["alert"], alert)


if __name__ == "__main__":
    run()
