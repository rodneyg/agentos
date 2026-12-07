"""t1151u: Google Docs and Sheets sync must run with Codex held (simulated CODEX_QUOTA.txt).
Docs were Codex-only and went stale from Nov 21 to Nov 23."""
import datetime as dt
import json
import os
import unittest
from _rt import Base


class DocsSyncCodexHold(Base):
    def test_docs_and_sheets_flush_without_codex(self):
        import google_outbox as go
        import docs_sync
        q = self.queue
        (q / "dispatch").mkdir(exist_ok=True)
        (q / "CODEX_QUOTA.txt").write_text("RESET_ET=2099-01-01 00:00:00\n")  # simulated hold
        home = q.parent
        (home / "agent-queue").mkdir(exist_ok=True)
        (home / "Work").mkdir(exist_ok=True)
        (home / "agent-queue" / "LESSONS.md").write_text("# L\n\n## 2026-11-23 06:35 ET - new lesson\nbody\n\n## Nov 1 2026 old\nx\n")
        ops = docs_sync.run(q, now=dt.datetime(2026, 11, 23, 6, 40))
        kinds = [o["kind"] for o in ops]
        self.assertTrue(all(k == "doc_append" for k in kinds))
        self.assertTrue(any("new lesson" in o["text"] and not o["text"].startswith("## ") for o in ops))
        self.assertFalse(any("old" in o["text"].splitlines()[0] for o in ops))
        go.enqueue(q, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "Log!A1", "values": [["x"]], "key": "k1"})
        seen = {}
        def fake_code(batch, queue):
            seen["kinds"] = sorted({b["kind"] for b in batch})
            return json.dumps({"results": [{"id": b["id"], "ok": True, "detail": "ok", "headers": [], "read_back": []} for b in batch]})
        def no_codex(*a, **k):
            raise AssertionError("Codex must not be called")
        old_code, old_codex = go.run_code, go.run_codex
        os.environ.pop("GOOGLE_OUTBOX_BACKEND", None)
        go.run_code, go.run_codex = fake_code, no_codex
        try:
            res = go.flush(q, force=True)
        finally:
            go.run_code, go.run_codex = old_code, old_codex
        self.assertEqual(seen.get("kinds"), ["doc_append", "sheet_values"], res)


if __name__ == "__main__":
    unittest.main()
