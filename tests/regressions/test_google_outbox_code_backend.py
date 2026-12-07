"""Incident COS-42 (Nov 22 2026): Codex hit its usage limit at 12:42 ET (reset Nov 28) and the Google
outbox stopped, because flushing a queue shelled out to `codex exec`. Fix: the default backend is
pure code (tools/sheets_code_writer.mjs through the signed-in agent profile); Codex is opt-in and is
never launched while codex_quota reports the limit (the flush returns deferred instead).
"""
import json
import os
import shutil
import subprocess
from pathlib import Path
from _rt import Base, run
import google_outbox as go


class CodeBackend(Base):
    def setUp(self):
        super().setUp()
        self._env = os.environ.pop("GOOGLE_OUTBOX_BACKEND", None)
        self._code, self._codex = go.run_code, go.run_codex

    def tearDown(self):
        go.run_code, go.run_codex = self._code, self._codex
        os.environ.pop("GOOGLE_OUTBOX_BACKEND", None)
        if self._env is not None:
            os.environ["GOOGLE_OUTBOX_BACKEND"] = self._env
        super().tearDown()

    def test_default_flush_uses_code_not_codex(self):
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "L!A1",
                                "values": [["v"]], "key": "k1"})
        go.enqueue(self.queue, {"kind": "doc_append", "document_id": "D", "text": "x", "key": "d1"})
        calls = []
        go.run_codex = lambda *a, **k: (_ for _ in ()).throw(AssertionError("codex launched"))

        def fake(ops, queue):
            calls.append([o["kind"] for o in ops])
            return json.dumps({"results": [{"id": o["id"], "ok": True, "detail": "read back matched",
                                            "headers": [], "read_back": ["v"]} for o in ops]})
        go.run_code = fake
        out = go.flush(self.queue, force=True)
        # t1151u: doc_append now runs Codex-free on tools/docs_code_writer.mjs, in the same flush
        self.assertEqual(out["done"], 2, out)
        self.assertEqual(sorted(calls[0]), ["doc_append", "sheet_values"])
        self.assertEqual(go.pending(self.queue), [])

    def test_codex_backend_defers_while_quota_flag_active(self):
        os.environ["GOOGLE_OUTBOX_BACKEND"] = "codex"
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "L!A1",
                                "values": [["v"]], "key": "k1"})
        import codex_quota
        import datetime as dt
        codex_quota.write_flag(self.queue, codex_quota.now_et() + dt.timedelta(hours=3), "limit")
        go.run_codex = lambda *a, **k: (_ for _ in ()).throw(AssertionError("launched into quota"))
        out = go.flush(self.queue, force=True)
        self.assertEqual(out["action"], "deferred", out)
        self.assertEqual(len(go.pending(self.queue)), 1)

    def test_writer_helpers_raw_and_csv(self):
        node = shutil.which("node") or "/opt/homebrew/bin/node"
        if not Path(node).exists():
            self.skipTest("node missing")
        writer = Path(go.__file__).resolve().parent / "sheets_code_writer.mjs"
        js = (f"const m = await import({json.dumps(str(writer))});"
              "console.log(JSON.stringify([m.parseRange(\"'Odds Ledger'!A1:J120\"), m.parseRange('Log!A1628'),"
              "m.toTSV([['=SUM(A1)', '-5', '-x', 'a\\tb'], ['line\\nbreak', 3]]), m.parseCSV('a,\"b,c\"\\n\"q\"\"x\",2\\n'),"
              "m.numToCol(28), m.colToNum('AB')]))")
        p = subprocess.run([node, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-400:])
        a, b, tsv, csv, col, num = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual((a["tab"], a["c1"], a["r1"], a["c2"], a["r2"]), ("Odds Ledger", 1, 1, 10, 120))
        self.assertEqual((b["tab"], b["r1"], b["r2"]), ("Log", 1628, None))
        self.assertEqual(tsv, "'=SUM(A1)\t-5\t'-x\ta b\nline break\t3")
        self.assertEqual(csv, [["a", "b,c"], ['q"x', "2"]])
        self.assertEqual((col, num), ("AB", 28))


if __name__ == "__main__":
    run()
