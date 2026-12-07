"""t1169u (Nov 24 2026): failed ops sort last and a batch stops at the cell cap, so a 1677-cell Log op waited
behind a Summary row that the producer re-enqueued every pass and never got a turn. The longest-eligible op
now goes first once it has waited GOOGLE_OUTBOX_STARVE_SEC."""
import json
import time
from _rt import Base
import google_outbox as go


class StarveT1169u(Base):
    def setUp(self):
        super().setUp()
        self._code = go.run_code
        self._be = go.os.environ.pop("GOOGLE_OUTBOX_BACKEND", None)

    def tearDown(self):
        go.run_code = self._code
        if self._be is not None:
            go.os.environ["GOOGLE_OUTBOX_BACKEND"] = self._be
        super().tearDown()

    def test_promote_unit(self):
        ts = 10_000.0
        a = {"id": "a", "queued_at": ts - 5}
        b = {"id": "b", "queued_at": ts - 9000, "attempts": 1, "retry_after": ts - 1200}
        c = {"id": "c", "queued_at": ts - 9000, "attempts": 1, "retry_after": ts + 50}
        self.assertEqual([o["id"] for o in go.promote_starved([a, b, c], ts, starve_sec=600)], ["b", "a", "c"])
        self.assertEqual([o["id"] for o in go.promote_starved([a, c], ts, starve_sec=600)], ["a", "c"])
        self.assertEqual([o["id"] for o in go.promote_starved([a, b], ts, lambda o: o["id"] != "b", 600)], ["a", "b"])

    def test_big_failed_op_gets_a_turn(self):
        big = [[str(i)] * 13 for i in range(130)]
        go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "S", "range": "Log!A1826",
                                "values": big, "key": "coalesced-values:Log:x:0"})
        path = self.queue / go.OUTBOX_REL
        ops = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
        ops[0].update(attempts=1, last_error="name-box mismatch", retry_after=time.time() - 1200)
        path.write_text("".join(json.dumps(o) + "\n" for o in ops))
        for i in range(3):
            go.enqueue(self.queue, {"kind": "sheet_values", "spreadsheet_id": "T", "range": f"Summary!A{i + 1}",
                                    "values": [["x", str(i)]], "key": f"distribution-log:Summary:{i + 1}"})
        sent = []

        def fake(batch, queue):
            sent.append([o["key"] for o in batch])
            return json.dumps({"results": [{"id": o["id"], "ok": True, "detail": "matched", "headers": [], "read_back": []}
                                           for o in batch]})
        go.run_code = fake
        go.flush(self.queue)
        self.assertEqual(sent[0][0], "coalesced-values:Log:x:0", sent)


if __name__ == "__main__":
    import unittest
    unittest.main()
