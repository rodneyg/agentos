"""Incident: 5 AM Nov 21 2026 proof-sheet writes sat behind large Board drains
and flushes died with Codex SIGTERM after --detach, because detach forked only
after drain in the caller's process group.

Fix: prefer proof-sheet: and board-header keys when building a flush batch, and
re-exec --detach flushes in a new session before any drain so the parent can
return without taking the flush down with it.
"""
import json
import os
from _rt import Base, run
import google_outbox as go


class FlushPriorityDetach(Base):
    def test_flush_batch_prefers_proof_sheet_over_older_large_ops(self):
        # Three older 1000-cell ops would fill MAX_CELLS=2500 before a newer
        # proof-sheet write is reached if selection is FIFO-only.
        # Non-overlapping 100-row blocks (overlapping anchors are merged row-wise since Nov 21 8:30 PM).
        big = [["x"] * 10 for _ in range(100)]
        for n in range(3):
            go.enqueue(self.queue, {
                "kind": "sheet_values", "spreadsheet_id": "S",
                "range": f"Log!A{n*100+1}", "values": big, "key": f"distribution-log:Log:{n}",
            })
        go.enqueue(self.queue, {
            "kind": "sheet_values", "spreadsheet_id": "P",
            "range": "Utilization!A2", "values": [["when", "v"]],
            "key": "proof-sheet:Utilization:20261121-overnight",
        })
        seen = []

        def runner(prompt):
            seen.append(prompt)
            # The flush prompt carries op id/range/values, not the queue key.
            ids = [o["id"] for o in go.pending(self.queue) if o.get("id") and o["id"] in prompt]
            return json.dumps({"results": [
                {"id": i, "ok": True, "detail": "ok"} for i in ids
            ]})

        out = go.flush(self.queue, runner=runner, force=True)
        self.assertTrue(seen, "flush must call the runner")
        prompt = seen[0]
        proof_at = prompt.find("Utilization!A2")
        log_at = prompt.find("Log!A")
        self.assertNotEqual(proof_at, -1, "proof-sheet range must be in the batch")
        self.assertTrue(log_at == -1 or proof_at < log_at, "proof-sheet range must be sent before older large ops")
        left_keys = [o.get("key") for o in go.pending(self.queue)]
        self.assertNotIn("proof-sheet:Utilization:20261121-overnight", left_keys)
        leftover_logs = [k for k in left_keys if str(k).startswith("distribution-log:") or str(k).startswith("coalesced-values:")]
        self.assertEqual(len(leftover_logs), 1, left_keys)

    def test_detach_spawns_new_session_before_drain(self):
        os.environ.pop("GOOGLE_OUTBOX_DETACHED", None)
        calls = {"popen": 0, "drain": 0}

        def fake_popen(cmd, **kwargs):
            calls["popen"] += 1
            calls["cmd"] = cmd
            calls["kwargs"] = kwargs
            self.assertTrue(kwargs.get("start_new_session"), "must start a new session")
            self.assertEqual(kwargs["env"].get("GOOGLE_OUTBOX_DETACHED"), "1")
            self.assertNotIn("--detach", cmd)

            class Proc:
                pid = 999

            return Proc()

        def fake_drain(*_a, **_k):
            calls["drain"] += 1
            return 0

        orig_popen = go.subprocess.Popen
        orig_board = go.drain_board_pending
        orig_task = go.drain_task_pending
        go.subprocess.Popen = fake_popen
        go.drain_board_pending = fake_drain
        go.drain_task_pending = fake_drain
        try:
            rc = go.main([
                "flush", "--force", "--detach", "--queue", str(self.queue),
            ])
        finally:
            go.subprocess.Popen = orig_popen
            go.drain_board_pending = orig_board
            go.drain_task_pending = orig_task
            os.environ.pop("GOOGLE_OUTBOX_DETACHED", None)
        self.assertEqual(rc, 0)
        self.assertEqual(calls["popen"], 1)
        self.assertEqual(calls["drain"], 0, "parent must not drain before spawn")


if __name__ == "__main__":
    run()
