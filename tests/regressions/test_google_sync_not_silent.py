"""Incident: Mini Google syncs failed silently with no-token (Nov 20 2026 steering 9:37 PM ET):
distribution-log-sync.log had 102 no-token passes, docs_freshness printed "proof Docs tab: skipped
(no Google token)", the Board pending-board-update.tsv and Needs Rodney tab waited on a Grok monitor.
Root cause: GOOGLE_SHEETS_ACCESS_TOKEN does not exist on the Mini, and every caller treated a missing
token as a quiet skip.
Fix: tools/google_outbox.py queues writes and flushes them in ONE batched signed-in Codex call per
run (same path as docs_freshness reads), marks ops done only on per-op ok with read-back, and
raises ALERT-GSYNC when writes stop landing.
"""
import json
import os
from _rt import Base, run
import google_outbox as go


def ok_runner(seen):
    def _r(prompt):
        seen.append(prompt)
        body = prompt.split("OPS_JSON:", 1)[-1] if "OPS_JSON:" in prompt else prompt
        ids = [o["id"] for o in go.pending(QUEUE_REF[0])]
        return json.dumps({"results": [{"id": i, "ok": True, "detail": "read back"} for i in ids]})
    return _r


QUEUE_REF = [None]


class GoogleSync(Base):
    def setUp(self):
        super().setUp()
        QUEUE_REF[0] = self.queue
        os.environ.pop("GOOGLE_SHEETS_ACCESS_TOKEN", None)

    def test_many_writes_one_call(self):
        for n in range(5):
            go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": f"T!A{n+1}",
                                    "values": [["x"]], "key": f"k{n}"})
        seen = []
        out = go.flush(self.queue, runner=ok_runner(seen), force=True)
        self.assertEqual(len(seen), 1, "all pending writes go out in one batched call")
        self.assertEqual(out["done"], 5)
        self.assertEqual(go.pending(self.queue), [])
        second = go.flush(self.queue, runner=ok_runner(seen))
        self.assertEqual(second["action"], "empty")
        self.assertEqual(len(seen), 1)

    def test_rate_limited_between_runs(self):
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "T!A1", "values": [["x"]], "key": "a"})
        seen = []
        go.flush(self.queue, runner=lambda p: (_ for _ in ()).throw(RuntimeError("codex down")), force=True)
        out = go.flush(self.queue, runner=ok_runner(seen))
        self.assertEqual(out["action"], "wait")
        self.assertEqual(seen, [])

    def test_failures_raise_alert_not_silence(self):
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "T!A1", "values": [["x"]], "key": "a"})
        alerts = []
        for _ in range(3):
            go.flush(self.queue, runner=lambda p: "not json", force=True)
        go.check_alerts(self.queue, alert_fn=lambda q, k, r: alerts.append((k, r)), clear_fn=lambda *a: None)
        self.assertTrue(alerts and alerts[0][0] == "GSYNC", "three failed flushes must raise ALERT-GSYNC")
        self.assertEqual(len(go.pending(self.queue)), 1, "a failed write is kept, never dropped")

    def test_partial_result_keeps_failed_op(self):
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "T!A1", "values": [["x"]], "key": "a"})
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "T!A2", "values": [["y"]], "key": "b"})
        ids = {o["key"]: o["id"] for o in go.pending(self.queue)}
        res = json.dumps({"results": [{"id": ids["a"], "ok": True, "detail": "ok"}, {"id": ids["b"], "ok": False, "detail": "403"}]})
        go.flush(self.queue, runner=lambda p: res, force=True)
        left = go.pending(self.queue)
        self.assertEqual([o["key"] for o in left], ["b"])
        self.assertEqual(left[0]["attempts"], 1)

    def test_delta_only_changed_rows_after_confirm(self):
        vals = [["h1", "h2"], ["a", "1"], ["b", "2"]]
        self.assertEqual(go.enqueue_sheet_delta(self.queue, "dl:Log", "S", "Log", vals), 1)
        go.flush(self.queue, runner=ok_runner([]), force=True)
        self.assertEqual(go.enqueue_sheet_delta(self.queue, "dl:Log", "S", "Log", vals), 0, "nothing changed")
        vals[2][1] = "3"
        self.assertEqual(go.enqueue_sheet_delta(self.queue, "dl:Log", "S", "Log", vals), 1)
        op = go.pending(self.queue)[0]
        self.assertEqual(op["range"], "Log!A3")
        self.assertEqual(op["values"], [["b", "3"]])

    def test_distribution_log_no_token_queues(self):
        import distribution_log as dl
        (self.queue / "distribution-log.tsv").write_text("")
        try:
            dl.append_row if hasattr(dl, "append_row") else None
        except Exception:
            pass
        res = dl.sync_sheet(self.queue, spreadsheet_id="SHEET123", token="")
        self.assertNotEqual(res.get("reason"), "no-token", "no token must not be a silent skip")
        self.assertIn(res.get("reason"), ("queued-outbox",), res)

    def test_board_pending_rows_drain_from_eof(self):
        p = self.queue / "pending-board-update.tsv"
        hdr = "task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et\n"
        p.write_text(hdr + "T-1\tboard\tTasks\tT-1\tStatus\tDone\tx\n")
        self.assertEqual(go.drain_board_pending(self.queue), 0, "first run only records EOF")
        with p.open("a") as fh:
            fh.write("T-2\tboard\tTasks\tT-2\tStatus\tVerified\ty\n")
            fh.write("T-2\tboard\tTasks\tT-2\tStatus\tDone\tz\n")
            fh.write("J-1\tjobs\tJobs\t5\tStatus\tApplied\tz\n")
        self.assertEqual(go.drain_board_pending(self.queue), 2)
        ops = go.pending(self.queue)
        self.assertEqual(len(ops), 1, "later value for the same cell replaces the earlier op")
        self.assertEqual((ops[0]["row_key"], ops[0]["field"], ops[0]["value"]), ("T-2", "Status", "Done"))

    def test_new_alert_kinds_pass_the_ask_gate(self):
        import needs_rodney_guard as nrg
        for kind in ("GSYNC", "DISPATCH-CRASH"):
            self.assertEqual(nrg.gate_alert(kind, "Google writes are not landing: 3 pending").action, "ALLOW", kind)


if __name__ == "__main__":
    run()
