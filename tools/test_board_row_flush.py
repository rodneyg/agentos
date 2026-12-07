#!/usr/bin/env python3
"""Tests for board_row_flush.py (t1236u). Temp queue only, no network."""
import json
import tempfile
import time
import unittest
from pathlib import Path

import board_row_flush as b


def _write_tsv(path: Path, rows: list[list[str]], header=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    if header:
        lines.append("\t".join(b.HEADER))
    for row in rows:
        lines.append("\t".join(row))
    path.write_text("\n".join(lines) + "\n")


class BoardRowFlushTests(unittest.TestCase):
    def test_dedupes_by_id_latest_file_wins_and_skips_applied(self):
        with tempfile.TemporaryDirectory() as t:
            q = Path(t)
            nxt = q / "next-queue"
            nxt.mkdir()
            _write_tsv(nxt / "pending-board-rows-20261120-1025.tsv", [
                ["T-1", "", "Old title", "d", "Jobs", "Ready", "Codex", "2026-11-20", "", ""],
                ["T-2", "", "Keep me", "d", "Jobs", "Ready", "Codex", "2026-11-20", "", ""],
            ])
            time.sleep(0.05)
            _write_tsv(nxt / "pending-board-rows-20261124-1948.tsv", [
                ["T-1", "", "New title", "d", "Jobs", "Ready", "Claude", "2026-11-24", "", ""],
            ])
            (nxt / "pending-board-rows-already.tsv.applied").write_text("ID\nT-9\n")
            files = b.pending_files(q)
            self.assertEqual({p.name for p in files}, {
                "pending-board-rows-20261120-1025.tsv",
                "pending-board-rows-20261124-1948.tsv",
            })
            rows = b.collect_rows(files)
            self.assertEqual(set(rows), {"T-1", "T-2"})
            self.assertEqual(rows["T-1"][2], "New title")

    def test_flush_skips_existing_ids_marks_applied_and_read_back(self):
        with tempfile.TemporaryDirectory() as t:
            q = Path(t)
            nxt = q / "next-queue"
            nxt.mkdir()
            _write_tsv(nxt / "pending-board-rows-20261120-1050.tsv", [
                ["T-10", "", "Already there", "d", "Jobs", "Ready", "Codex", "", "", ""],
                ["T-11", "", "New one", "d", "Jobs", "Ready", "Codex", "", "", ""],
            ])
            res = b.flush(q, existing={"T-10"}, dry_run=True)
            self.assertEqual(res["collected"], 2)
            self.assertEqual(res["already_on_board"], 1)
            self.assertEqual(res["to_append"], 1)
            self.assertEqual(res["ids"], ["T-11"])
            # dry-run must not rename
            self.assertTrue((nxt / "pending-board-rows-20261120-1050.tsv").exists())
            # Nov 27 2026: no last_row is needed any more. The rows go out as ONE keyed upsert by ID (never a
            # positional sheet_values block), and the files retire once that op sits in the outbox.
            (q / "dispatch").mkdir(exist_ok=True)
            res2 = b.flush(q, existing={"T-10"}, dry_run=False)
            self.assertEqual(res2["ids"], ["T-11"])
            import google_outbox as go
            ops = go.pending(q)
            self.assertEqual([o["kind"] for o in ops], ["sheet_bulk_update_by_key"])
            self.assertEqual(ops[0]["key_header"], "ID")
            self.assertEqual(ops[0]["queued_at"], b.source_enqueued_at(nxt / "pending-board-rows-20261120-1050.tsv"))
            self.assertNotIn("range", ops[0])
            self.assertIn("Done at (ET)", ops[0]["fields"])
            self.assertTrue((nxt / "pending-board-rows-20261120-1050.tsv.applied").exists())
            (nxt / "pending-board-rows-20261120-1050.tsv.applied").rename(nxt / "pending-board-rows-20261120-1050.tsv")
            # With last_row, a sheet_values op can be queued; hook enqueue to skip Sheets.
            (q / "state").mkdir(exist_ok=True)
            (q / "state" / "board-ids-cache.json").write_text('{"ids": ["T-10"], "last_row": 100}\n')
            orig = b.enqueue_append
            def fake(queue, rows, dry_run=False, queued_at=None):
                return {"queued": len(rows), "ids": [r[0] for r in rows], "range": "Tasks!A101:R101", "landed": True, "last_row_after": 101}
            b.enqueue_append = fake
            try:
                res3 = b.flush(q, existing={"T-10"}, dry_run=False)
            finally:
                b.enqueue_append = orig
            self.assertEqual(res3["ids"], ["T-11"])
            self.assertFalse((nxt / "pending-board-rows-20261120-1050.tsv").exists())
            self.assertTrue((nxt / "pending-board-rows-20261120-1050.tsv.applied").exists())
            rb = b.read_back_ok({"T-10", "T-11"}, ["T-11"])
            self.assertTrue(rb["ok"])
            rb_bad = b.read_back_ok({"T-10"}, ["T-11"])
            self.assertFalse(rb_bad["ok"])
            self.assertEqual(rb_bad["missing"], ["T-11"])

    def test_retry_keeps_first_timestamp_and_stable_key(self):
        with tempfile.TemporaryDirectory() as t:
            q = Path(t)
            (q / "dispatch").mkdir()
            rows = [["T-99", "", "title", "d", "Jobs", "Ready", "Codex", "", "", ""]]
            first = b.enqueue_append(q, rows, queued_at=1000.0)
            second = b.enqueue_append(q, rows, queued_at=2000.0)
            import google_outbox as go
            (op,) = go.pending(q)
            self.assertEqual(first["keyed"], True)
            self.assertEqual(second["keyed"], True)
            self.assertEqual(op["key"], "board-row-flush:" + __import__("hashlib").sha1(b"T-99").hexdigest()[:16])
            self.assertEqual(op["queued_at"], 1000.0)
            self.assertEqual(op["first_enqueued_at"], 1000.0)

    def test_superseded_and_duplicate_updates_never_overwrite_current(self):
        """Advisor S1: current update, then a duplicate, then an older one. One row, current status and evidence,
        and a superseded entry in the log."""
        with tempfile.TemporaryDirectory() as t:
            q = Path(t)
            (q / "state").mkdir()
            hdr = "id\trev\toutcome\n"
            (q / "state" / "delegation_log.tsv").write_text(hdr + "D-0100\t1\tpending\nD-0100\t2\tsuccess\n")
            sheet = {"T-500": {"Status": "In Progress", "Result / PR link": ""}}  # fixture Board, one row

            def write(row_id, fields):
                sheet[row_id].update(fields)
            cur = {"did": "D-0100", "rev": 2, "row_id": "T-500", "fields": {"Status": "Done", "Result / PR link": "https://example.test/pr/1"}}
            old = {"did": "D-0100", "rev": 1, "row_id": "T-500", "fields": {"Status": "In Progress", "Result / PR link": ""}}
            self.assertEqual(b.deliver_update(q, cur, write)["verdict"], "delivered")
            self.assertEqual(b.deliver_update(q, cur, write)["verdict"], "duplicate")
            self.assertEqual(b.deliver_update(q, old, write)["verdict"], "superseded")
            self.assertEqual(len(sheet), 1)
            self.assertEqual(sheet["T-500"]["Status"], "Done")
            self.assertEqual(sheet["T-500"]["Result / PR link"], "https://example.test/pr/1")
            log = (q / b.SUPERSEDED_LOG).read_text()
            self.assertIn("superseded", log)
            self.assertIn("D-0100\t1\t2\tsuperseded", log)

    def test_update_older_than_mini_is_superseded_even_when_never_delivered(self):
        with tempfile.TemporaryDirectory() as t:
            q = Path(t)
            (q / "state").mkdir()
            (q / "state" / "delegation_log.tsv").write_text("id\trev\nD-0101\t3\n")
            calls = []
            res = b.deliver_update(q, {"did": "D-0101", "rev": 2, "row_id": "T-1", "fields": {"Status": "Done"}}, lambda *a: calls.append(a))
            self.assertEqual(res["verdict"], "superseded")
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
