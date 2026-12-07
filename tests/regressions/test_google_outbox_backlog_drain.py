"""Incident: Nov 21 2026 the Google outbox sat at 152-158 pending for hours. Causes:
109 per-task Tasks bulk ops that could never drain at one chunk per 30 minutes, 7 ops
stuck at MAX_ATTEMPTS from SIGTERM (a transient, not a Google failure), the 30 minute
interval applied even with a backlog, and a user-visible doc_append queued behind drains.
Fix: coalesce bulk ops per tab, reset transient attempts, short backlog interval,
doc_append priority.
"""
import json
from _rt import Base, run
import google_outbox as go

FIELDS = ["Status", "Notes"]


def bulk(n, status="Done", notes=""):
    return {"kind": "sheet_bulk_update_by_key", "spreadsheet_id": "B", "tab": "Tasks", "key_header": "ID",
            "fields": FIELDS, "rows": [[f"T-{n}", status, notes]], "key": f"task-drain:{n}", "source": "t"}


class BacklogDrain(Base):
    def test_original_enqueue_time_survives_keyed_batch_transfer(self):
        go.enqueue(self.queue, bulk(1), now=1000.0)
        go.enqueue(self.queue, bulk(2), now=2000.0)
        go.coalesce_pending(self.queue)
        (transferred,) = go.pending(self.queue)
        self.assertEqual(transferred["queued_at"], 1000.0)
        self.assertEqual(transferred["first_enqueued_at"], 1000.0)

    def test_many_bulk_ops_coalesce_and_later_value_wins(self):
        for n in range(109):
            go.enqueue(self.queue, bulk(n))
        go.enqueue(self.queue, bulk(5, status="Failed", notes="n"))  # replaced key
        out = go.coalesce_pending(self.queue)
        self.assertEqual(out["before"], 109)
        self.assertLessEqual(out["after"], -(-109 // go.BULK_MAX_ROWS), out)  # 1123-2100: chunk size is BULK_MAX_ROWS
        rows = [r for op in go.pending(self.queue) for r in op["rows"]]
        self.assertEqual(len(rows), 109)
        self.assertEqual([r for r in rows if r[0] == "T-5"][0][1], "Failed")

    def test_cell_merge_keeps_nonempty(self):
        a = bulk(1, status="Running", notes="first")
        b = dict(bulk(1, status="Done", notes=""), key="task-drain:other")
        go.enqueue(self.queue, a); go.enqueue(self.queue, b)
        go.coalesce_pending(self.queue)
        (op,) = go.pending(self.queue)
        self.assertEqual(op["rows"], [["T-1", "Done", "first"]])

    def test_transient_attempts_reset(self):
        op = go.enqueue(self.queue, {"kind": "doc_append", "document_id": "D", "text": "x", "key": "d"})
        rows = [dict(op, attempts=3, last_error="RuntimeError: codex exec exit -15 with no result")]
        go._write_jsonl(self.queue / go.OUTBOX_REL, rows)
        go.coalesce_pending(self.queue)
        self.assertEqual(go.pending(self.queue)[0]["attempts"], 0)

    def test_real_failures_stay_failed(self):
        op = go.enqueue(self.queue, {"kind": "doc_append", "document_id": "D", "text": "x", "key": "d"})
        go._write_jsonl(self.queue / go.OUTBOX_REL, [dict(op, attempts=3, last_error="header not found: Foo")])
        go.coalesce_pending(self.queue)
        self.assertEqual(go.pending(self.queue)[0]["attempts"], 3)

    def test_backlog_uses_short_interval_and_doc_goes_first(self):
        for n in range(30):
            go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": f"L!A{n}",
                                    "values": [["v"]], "key": f"distribution-log:L:{n}"}, now=1000.0 + n)
        go.enqueue(self.queue, {"kind": "doc_append", "document_id": "D", "text": "hardening", "key": "doc"}, now=2000.0)
        # Extra docs keep a leftover after the first chunk; log rows now coalesce into one op.
        for i in range(20):
            go.enqueue(self.queue, {"kind": "doc_append", "document_id": f"E{i}", "text": "x", "key": f"doc-extra-{i}"}, now=2001.0 + i)
        seen = []

        def runner(prompt):
            seen.append(prompt)
            ids = [o["id"] for o in go.pending(self.queue) if o["id"] in prompt]
            return json.dumps({"results": [{"id": i, "ok": True, "detail": "ok"} for i in ids]})

        go.flush(self.queue, runner=runner, force=True, now=3000.0)
        self.assertIn("hardening", seen[0], "doc_append must be in the first chunk")
        st = go.load_state(self.queue)
        self.assertTrue(st.get("backlog_pending"))
        w = go.flush(self.queue, runner=runner, now=3000.0 + go.BACKLOG_SEC - 5)
        self.assertEqual(w["action"], "wait")
        again = go.flush(self.queue, runner=runner, now=3000.0 + go.BACKLOG_SEC + 5)
        self.assertEqual(again["action"], "flushed", "a backlog must not wait the 30 minute interval")

    def test_distribution_log_rows_coalesce_and_later_value_wins(self):
        for n in range(30):
            go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": f"Log!A{n+1}",
                                    "values": [[f"v{n}"]], "key": f"distribution-log:Log:{n}"}, now=1000.0 + n)
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "Log!A5",
                                "values": [["later"]], "key": "distribution-log:Log:4"}, now=2000.0)
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "T", "range": "Log!A1",
                                "values": [["other"]], "key": "distribution-log:other:1"}, now=1500.0)
        out = go.coalesce_pending(self.queue)
        self.assertEqual(out["before"], 31)
        self.assertLessEqual(out["after"], -(-109 // go.BULK_MAX_ROWS), out)  # 1123-2100: chunk size is BULK_MAX_ROWS
        pending = go.pending(self.queue)
        logs = [op for op in pending if op.get("spreadsheet_id") == "S"]
        self.assertEqual(len(logs), 1)
        by_range = {part["range"]: part["values"] for part in logs[0]["ranges"]}
        self.assertEqual(len(by_range), 30)
        self.assertEqual(by_range["Log!A5"], [["later"]])

    def test_task_drain_different_fields_coalesce(self):
        go.enqueue(self.queue, {"kind": "sheet_bulk_update_by_key", "spreadsheet_id": "B", "tab": "Tasks",
                                "key_header": "ID", "fields": ["Status"], "rows": [["T-1", "Done"]], "key": "task-drain:a"})
        go.enqueue(self.queue, {"kind": "sheet_bulk_update_by_key", "spreadsheet_id": "B", "tab": "Tasks",
                                "key_header": "ID", "fields": ["Status", "Notes"], "rows": [["T-1", "", "n"], ["T-2", "Done", ""]],
                                "key": "task-drain:b"})
        out = go.coalesce_pending(self.queue)
        self.assertEqual(out["after"], 1, out)
        (op,) = go.pending(self.queue)
        self.assertEqual(op["fields"], ["Status", "Notes"])
        rows = {r[0]: r[1:] for r in op["rows"]}
        self.assertEqual(rows["T-1"], ["Done", "n"])
        self.assertEqual(rows["T-2"], ["Done", ""])

    def test_same_key_reenqueue_keeps_id_when_payload_matches(self):
        a = go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "Log!A1",
                                    "values": [["v"]], "key": "distribution-log:Log:1"}, now=1000.0)
        b = go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "Log!A1",
                                    "values": [["v"]], "key": "distribution-log:Log:1"}, now=2000.0)
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(b["queued_at"], 1000.0)
        c = go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "Log!A1",
                                    "values": [["new"]], "key": "distribution-log:Log:1"}, now=3000.0)
        self.assertNotEqual(c["id"], a["id"])

    def test_empty_result_flush_keeps_short_backlog_interval(self):
        for n in range(5):
            go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": f"Log!A{n}",
                                    "values": [["v"]], "key": f"distribution-log:Log:{n}"}, now=1000.0 + n)
        go.flush(self.queue, runner=lambda prompt: {"results": []}, force=True, now=3000.0)
        st = go.load_state(self.queue)
        self.assertTrue(st.get("backlog_pending"))
        # Must not start the 30 minute clock after a no-result flush.
        again = go.flush(self.queue, runner=lambda prompt: {"results": []}, force=False, now=3000.0 + 200)
        self.assertEqual(again["action"], "flushed")
        self.assertLess(200, go.MIN_INTERVAL_SEC)


class OneFlushAtATime(Base):
    def test_overlapping_flush_returns_busy_and_runs_codex_once(self):
        go.enqueue(self.queue, {"kind": "doc_append", "document_id": "D", "text": "x", "key": "d"})
        calls, inner = [], {}

        def runner(prompt):
            calls.append(1)
            # a second caller arrives while the first is still inside codex
            inner["res"] = go.flush(self.queue, runner=runner, force=True)
            ids = [o["id"] for o in go.pending(self.queue) if o["id"] in prompt]
            return json.dumps({"results": [{"id": i, "ok": True, "detail": "ok", "headers": [], "read_back": []} for i in ids]})

        out = go.flush(self.queue, runner=runner, force=True)
        self.assertEqual(out["action"], "flushed")
        self.assertEqual(inner["res"]["action"], "busy")
        self.assertEqual(len(calls), 1)


class DocAppendIdempotent(Base):
    def test_doc_append_carries_marker_and_prompt_checks_it(self):
        op = go.enqueue(self.queue, {"kind": "doc_append", "document_id": "D", "text": "hello", "key": "k1"})
        self.assertRegex(op["text"], r"\[ob:[0-9a-f]{8}\]$")
        self.assertEqual(op["marker"], op["text"].split()[-1])
        again = go.enqueue(self.queue, dict(op, text=op["text"]))
        self.assertEqual(again["text"].count("[ob:"), 1, "marker must not be added twice")
        prompt = go.build_prompt([op])
        self.assertIn("already present", prompt)


class EmptyHeadersNotMismatch(Base):
    def test_empty_headers_array_is_not_a_header_mismatch(self):
        op = {"kind": "sheet_bulk_update_by_key", "key_header": "ID", "fields": ["Status"], "id": "a"}
        self.assertEqual(go.header_mismatch_reason({"id": "a", "ok": True, "detail": "ok", "headers": [], "read_back": []}, op), "")

    def test_real_row_one_with_missing_header_still_fails(self):
        op = {"kind": "sheet_bulk_update_by_key", "key_header": "ID", "fields": ["Status"], "id": "a"}
        r = go.header_mismatch_reason({"id": "a", "ok": True, "detail": "ok", "headers": ["ID", "State"], "read_back": []}, op)
        self.assertIn("missing Status", r)


class SchemaStrict(Base):
    """Nov 21 2026 8:45 AM ET: every flush died with 'codex exec exit 1 with no result' because
    RESULT_SCHEMA listed headers/read_back as optional and read_back had no items; the API
    rejects that (strict structured output). The runner swallowed stderr, so it looked transient."""

    def walk(self, node, path="$"):
        if isinstance(node, dict):
            if node.get("type") == "object":
                props = node.get("properties")
                self.assertIsNotNone(props, f"{path}: object without properties")
                self.assertEqual(sorted(node.get("required") or []), sorted(props), f"{path}: required must list every property")
                self.assertIs(node.get("additionalProperties"), False, path)
            if node.get("type") == "array":
                self.assertIn("items", node, f"{path}: array without items")
            for k, v in node.items():
                self.walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                self.walk(v, f"{path}[{i}]")

    def test_result_schema_is_strict_valid(self):
        self.walk(go.RESULT_SCHEMA)

    def test_prompt_asks_for_headers_and_read_back(self):
        p = go.build_prompt([{"kind": "doc_append", "document_id": "D", "text": "t", "id": "x", "key": "k"}])
        self.assertIn("read_back", p)
        self.assertIn("headers", p)

    def test_codex_failure_keeps_stderr_tail(self):
        import inspect
        self.assertIn("proc.stderr", inspect.getsource(go.run_codex))


class AdaptiveBatch(Base):
    """Nov 21 2026: an 8-op mixed batch was SIGTERMed (exit -15) again and again while one op at a time
    succeeded, so the outbox never drained. A transient failure halves the batch, a success doubles it."""

    def test_transient_failure_halves_then_success_regrows(self):
        for i in range(20):
            go.enqueue(self.queue, {"kind": "doc_append", "document_id": f"D{i}", "text": "x", "key": f"d{i}"})
        sizes = []

        def boom(prompt):
            sizes.append(prompt.count('"kind"'))
            raise RuntimeError("codex exec exit -15 with no result")

        def ok(prompt):
            ids = [o["id"] for o in go.pending(self.queue) if o["id"] in prompt]
            sizes.append(len(ids))
            return json.dumps({"results": [{"id": i, "ok": True, "detail": "ok", "headers": [], "read_back": []} for i in ids]})

        go.flush(self.queue, runner=boom, force=True)
        go.flush(self.queue, runner=boom, force=True)
        self.assertEqual(go.load_state(self.queue)["batch_cap"], go.MAX_OPS // 4)
        go.flush(self.queue, runner=ok, force=True)
        self.assertEqual(sizes[-1], go.MAX_OPS // 4)
        self.assertEqual(go.load_state(self.queue)["batch_cap"], go.MAX_OPS // 2)


class JobsDrainMapsRealHeaders(Base):
    """Nov 21 2026 9:19 AM ET: ALERT-GSYNC fired for the Jobs tab. Task files queued 'Notes (append)',
    'Note to append' and 'Receipt time' (not Jobs headers) with sheet row numbers as keys against the URL
    column, so the write could never succeed. The drain now maps them to Notes (append semantics) and keys
    numeric rows by row number."""

    def test_aliases_become_notes_and_numeric_keys_use_row_number(self):
        home = self.queue / "home"
        d = home / "T-950-x"
        d.mkdir(parents=True)
        (d / "pending-jobs-update.tsv").write_text(
            "task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et\n"
            "T-950\tjobs\tJobs\t102\tConfirmation\tTRUE\t2026-11-12 06:00\n"
            "T-950\tjobs\tJobs\t102\tReceipt time\t2026-11-12 06:03 ET\t2026-11-12 06:00\n"
            "T-950\tjobs\tJobs\t102\tNotes (append)\tGmail receipt abc\t2026-11-12 06:00\n"
            "T-950\tjobs\tJobs\thttps://x.example/job\tStatus\tApplied\t2026-11-12 06:00\n"
            "T-950\tjobs\tJobs\t102\tTotally Unknown\tz\t2026-11-12 06:00\n", encoding="utf-8")
        out = go.drain_task_pending(self.queue, home=home)
        ops = go.pending(self.queue)
        self.assertEqual(len(ops), 2, ops)
        by = {o["key_header"]: o for o in ops}
        self.assertIn("row number", by)
        self.assertIn("URL", by)
        row_op = by["row number"]
        self.assertEqual(row_op["fields"], ["Confirmation", "Notes"])
        self.assertEqual(row_op["append_fields"], ["Notes"])
        notes = row_op["rows"][0][2]
        self.assertIn("Gmail receipt abc", notes)
        self.assertIn("Receipt time: 2026-11-12 06:03 ET", notes)
        for o in ops:
            res = {"ok": True, "detail": "ok", "headers": go.JOBS_HEADERS}
            self.assertEqual(go.header_mismatch_reason(res, o), "")
        self.assertIn("append_fields", go.build_prompt([row_op]))
        self.assertIn("row number", go.build_prompt([row_op]))


class SignalRetry(Base):
    """Nov 21 2026: codex exec was SIGTERMed (exit -15) mid-run again and again, before any result,
    so nothing drained. run_codex retries a signal death; a real non-zero exit is not retried."""

    def _fake(self, body):
        import os, stat
        bin_path = self.queue / "fake-codex.sh"
        bin_path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
        bin_path.chmod(bin_path.stat().st_mode | stat.S_IEXEC)
        os.environ["GOOGLE_OUTBOX_CODEX_BIN"] = str(bin_path)
        self.addCleanup(os.environ.pop, "GOOGLE_OUTBOX_CODEX_BIN", None)

    def test_signal_death_is_retried_then_succeeds(self):
        counter = self.queue / "count.txt"
        self._fake(
            f'n=$(cat "{counter}" 2>/dev/null || echo 0); echo $((n+1)) > "{counter}"\n'
            'out=""; while [ $# -gt 0 ]; do [ "$1" = "--output-last-message" ] && out="$2"; shift; done\n'
            '[ "$n" -lt 1 ] && kill -TERM $$\n'
            'echo \'{"results": []}\' > "$out"\n')
        text = go.run_codex("p", self.queue)
        self.assertIn("results", text)
        self.assertEqual(counter.read_text().strip(), "2")

    def test_plain_failure_is_not_retried(self):
        counter = self.queue / "count2.txt"
        self._fake(f'n=$(cat "{counter}" 2>/dev/null || echo 0); echo $((n+1)) > "{counter}"\nexit 1\n')
        with self.assertRaises(RuntimeError):
            go.run_codex("p", self.queue)
        self.assertEqual(counter.read_text().strip(), "1")


class PoisonOpQuarantine(Base):
    """Nov 21 2026: one op that SIGTERMs codex every time sorted first and blocked the whole outbox.
    After POISON_AFTER solo signal deaths it is set aside so the others drain."""

    def test_poison_op_is_skipped_after_solo_signal_deaths(self):
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "A1", "values": [["poison"]], "key": "a-poison"})
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "A2", "values": [["fine"]], "key": "b-fine"})
        seen = []

        def runner(prompt):
            seen.append("poison" in prompt)
            if "poison" in prompt:
                raise RuntimeError("codex exec exit -15 with no result")
            ids = [o["id"] for o in go.pending(self.queue) if o["id"] in prompt]
            return json.dumps({"results": [{"id": i, "ok": True, "detail": "ok", "headers": [], "read_back": []} for i in ids]})

        for n in range(8):
            go.flush(self.queue, runner=runner, force=True, now=1000.0 + n)
        left = go.pending(self.queue)
        self.assertEqual([o["values"][0][0] for o in left], ["poison"], "the fine op must drain")
        self.assertGreaterEqual(left[0]["sig_fails"], go.POISON_AFTER)
        before = len(seen)
        go.flush(self.queue, runner=runner, force=True, now=1010.0)
        self.assertEqual(len(seen), before, "quarantined op is not retried for 30 minutes")
        go.flush(self.queue, runner=runner, force=True, now=1010.0 + go.POISON_QUARANTINE_SEC + 5)
        self.assertEqual(len(seen), before + 1)



    def test_coalesce_splits_when_cells_exceed_max(self):
        # Ten 300-cell Log ranges are 3000 cells, over MAX_CELLS=2500.
        # They must become at least two coalesced ops, each within the cap,
        # so flush does not send one doomed oversize batch.
        for i in range(10):
            go.enqueue(self.queue, {
                "kind": "sheet_values",
                "spreadsheet_id": "S",
                "range": f"Log!A{i * 300 + 1}",
                "values": [[f"c{j}"] for j in range(300)],
                "key": f"distribution-log:Log:{i + 1}",
            }, now=1000.0 + i)
        go.coalesce_pending(self.queue)
        pending = go.pending(self.queue)
        self.assertGreaterEqual(len(pending), 2, [go.cells(op) for op in pending])
        self.assertTrue(all(go.cells(op) <= go.MAX_CELLS for op in pending), [go.cells(op) for op in pending])
        ranges = []
        for op in pending:
            if op.get("ranges"):
                ranges.extend(p["range"] for p in op["ranges"])
            elif op.get("range"):
                ranges.append(op["range"])
        self.assertEqual(set(ranges), {f"Log!A{i * 300 + 1}" for i in range(10)})
        sent = []
        def runner(prompt):
            sent.append(prompt)
            ops = go.pending(self.queue)
            # pack happens after coalesce inside flush; only ops in this prompt
            return {"results": [{"id": op["id"], "ok": True, "readback": ["ok"]} for op in ops]}
        # flush will re-coalesce and pack under the cap
        # Use a runner that marks whatever was sent. We inspect via a spy on pack
        # by running flush and requiring progress (done>0) with no failed.
        def runner2(prompt):
            # ids are in the prompt JSON
            import json as _json, re as _re
            # Fallback: succeed every pending id under the cap
            results = []
            for op in go.pending(self.queue):
                if go.cells(op) <= go.MAX_CELLS:
                    results.append({"id": op["id"], "ok": True, "readback": ["ok"]})
            return {"results": results}
        out = go.flush(self.queue, runner=runner2, force=True, now=2000.0)
        self.assertEqual(out["action"], "flushed")
        self.assertGreater(out["done"], 0)
        self.assertEqual(out["failed"], 0)
        self.assertTrue(all(go.cells(op) <= go.MAX_CELLS for op in go.pending(self.queue)))


    def test_idempotent_match_detail_counts_as_success(self):
        go.enqueue(self.queue, {
            "kind": "sheet_values",
            "spreadsheet_id": "S",
            "range": "Log!A1",
            "values": [["v"]],
            "key": "distribution-log:Log:1",
        }, now=1000.0)
        op = go.pending(self.queue)[0]
        detail = ("All 13 ranges matched the batch write. "
                  "The batch reused existing values, spot-checked against the request.")
        def runner(prompt):
            return {"results": [{
                "id": op["id"], "ok": False, "detail": detail,
                "headers": [], "read_back": ["v"],
            }]}
        out = go.flush(self.queue, runner=runner, force=True, now=2000.0)
        self.assertEqual(out["action"], "flushed")
        self.assertEqual(out["done"], 1)
        self.assertEqual(out["failed"], 0)
        self.assertEqual(go.pending(self.queue), [])

    def test_header_mismatch_still_fails_even_with_match_words(self):
        go.enqueue(self.queue, {
            "kind": "sheet_bulk_update_by_key",
            "spreadsheet_id": "S",
            "tab": "Tasks",
            "key_header": "ID",
            "fields": ["Status"],
            "rows": [["T-1", "Done"]],
            "key": "task-drain:board:Tasks:1",
        }, now=1000.0)
        op = go.pending(self.queue)[0]
        def runner(prompt):
            return {"results": [{
                "id": op["id"], "ok": False,
                "detail": "missing header Status; values already present",
                "headers": ["ID", "Title"], "read_back": [],
            }]}
        out = go.flush(self.queue, runner=runner, force=True, now=2000.0)
        self.assertEqual(out["failed"], 1)
        self.assertEqual(out["done"], 0)
        self.assertEqual(len(go.pending(self.queue)), 1)


    def test_coalesce_merges_on_done_hashes_so_rows_do_not_requeue(self):
        # Three Log runs, each with its own on_done hash. Coalesce must keep all
        # of them so a successful flush updates state and enqueue_sheet_delta
        # does not put the same rows back.
        values = [["r1"], ["r2"], ["r3"]]
        queued = go.enqueue_sheet_delta(
            self.queue, "distribution-log:Log", "S", "Log", values, chunk=1, source="test", now=1000.0)
        self.assertEqual(queued, 3)
        go.coalesce_pending(self.queue)
        pending = go.pending(self.queue)
        self.assertEqual(len(pending), 1)
        hook = pending[0].get("on_done") or {}
        self.assertEqual(hook.get("state_key"), "distribution-log:Log")
        self.assertEqual(set(hook.get("state") or {}), {"1", "2", "3"})
        op = pending[0]
        def runner(prompt):
            return {"results": [{"id": op["id"], "ok": True, "detail": "ok", "headers": [], "read_back": ["r1"]}]}
        out = go.flush(self.queue, runner=runner, force=True, now=2000.0)
        self.assertEqual(out["done"], 1)
        self.assertEqual(go.pending(self.queue), [])
        state = go.load_state(self.queue).get("distribution-log:Log") or {}
        self.assertEqual(set(state), {"1", "2", "3"})
        again = go.enqueue_sheet_delta(
            self.queue, "distribution-log:Log", "S", "Log", values, chunk=1, source="test", now=3000.0)
        self.assertEqual(again, 0)
        self.assertEqual(go.pending(self.queue), [])

if __name__ == "__main__":
    run()
