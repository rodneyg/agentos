"""Incident: Nov 20-21 overnight. A Task Board header mismatch blocked writes for hours
while docs_freshness reported PASS because it only checked modifiedTime.
Fix: a renamed or missing header fails the flush (non-success), raises ALERT-GSYNC,
and docs_freshness.google-sync is FAIL.
"""
import json
from _rt import Base, run
import google_outbox as go
import docs_freshness


class HeaderMismatch(Base):
    def test_renamed_header_is_not_success_and_raises_alert(self):
        go.enqueue(self.queue, {
            "kind": "sheet_update_by_key", "spreadsheet_id": "S",
            "tab": "Tasks", "key_header": "ID", "row_key": "T-1",
            "field": "Done at (ET)", "value": "2026-11-21 00:00 ET", "key": "board:T-1:done",
        })
        alerts = []

        def runner(prompt):
            op = go.pending(self.queue)[0]
            # Row 1 was renamed: the Done at column is gone, replaced by "Finished".
            return json.dumps({"results": [{
                "id": op["id"], "ok": True, "detail": "wrote field",
                "headers": ["ID", "Title", "Status", "Finished"],
            }]})

        # check_alerts will also be called from flush; inject via alert through raise
        out = go.flush(self.queue, runner=runner, force=True, log=None)
        self.assertEqual(out.get("done"), 0, out)
        self.assertGreaterEqual(out.get("failed"), 1, out)
        self.assertTrue(out.get("header_mismatch"), out)
        self.assertIn("header mismatch", out["header_mismatch"])
        pending = go.pending(self.queue)
        self.assertEqual(len(pending), 1)
        # Alert is recorded on state and flag or via raise_alert
        st = go.load_state(self.queue)
        self.assertTrue(st.get("header_mismatch"))
        alerted = go.check_alerts(self.queue, alert_fn=lambda q, k, r: alerts.append((k, r)), clear_fn=lambda *a: None)
        self.assertTrue(alerted.get("alert"), alerted)
        self.assertTrue(alerts or alerted.get("header_mismatch"))
        self.assertNotEqual(alerted.get("reason", "")[:4].upper(), "PASS")

    def test_docs_freshness_fails_when_header_mismatch_is_set(self):
        st = {"header_mismatch": "header mismatch: missing Done at (ET); row1=ID, Title, Done at"}
        go.save_state(self.queue, st)
        row = docs_freshness._google_sync_row(self.queue, docs_freshness.now_et())
        self.assertEqual(row.get("status"), "FAIL")
        self.assertIn("header mismatch", row.get("detail") or "")

    def test_ok_write_with_matching_headers_still_succeeds(self):
        go.enqueue(self.queue, {
            "kind": "sheet_values", "spreadsheet_id": "S", "range": "T!A1",
            "values": [["ok"]], "key": "k1",
        })
        op_id = go.pending(self.queue)[0]["id"]
        out = go.flush(self.queue, runner=lambda p: json.dumps({
            "results": [{"id": op_id, "ok": True, "detail": "read back", "read_back": [["ok"]],
                         "headers": ["ID"]}]
        }), force=True)
        self.assertEqual(out.get("done"), 1, out)
        self.assertFalse(out.get("header_mismatch"))
        self.assertEqual(go.pending(self.queue), [])


if __name__ == "__main__":
    run()
