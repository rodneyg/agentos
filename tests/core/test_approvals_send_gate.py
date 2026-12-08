"""Send-time edges of the approval gate (core/approvals.py ApprovalLedger.send and check).

The existing approval tests cover the happy path, a made-up id, expiry, content edits passed in
by the caller, guard-blocked staging and rejection. These cover what can go wrong between
approval and send: the staged file changing on disk, guards that start failing after approval,
an action that returns no proof or raises, a duplicated grant, and state changes that must block
a new approval. Every case asserts that nothing was written to the outbox and no "sent" event
was recorded, because a refused send that still leaves a trace is not fail closed.
"""
import json
import unittest

from _base import CoreCase
from core import util
from core.approvals import ApprovalError, ApprovalLedger

ITEM = {"channel": "fake-email", "to": "me@example.com", "subject": "Hi", "body": "Short note."}


class _StubPack:
    """Wraps the real example pack but lets a test replace the action's return value."""

    def __init__(self, real, send_result=None, send_raises=None):
        self.real = real
        self.send_result = send_result
        self.send_raises = send_raises
        self.sends = 0

    def check_outbound(self, item):
        return self.real.check_outbound(item)

    def send(self, item, approval):
        self.sends += 1
        if self.send_raises is not None:
            raise self.send_raises
        return self.send_result


class SendGateTests(CoreCase):
    def setUp(self):
        super().setUp()
        self.led = ApprovalLedger(self.cfg.state_dir)

    # helpers
    def events(self, name):
        return [e for e in util.read_jsonl(self.led.ledger) if e.get("event") == name]

    def outbox(self):
        d = self.cfg.state_dir / "outbox"
        return sorted(d.glob("*")) if d.exists() else []

    def assert_nothing_sent(self):
        self.assertEqual(self.events("sent"), [])
        self.assertEqual(self.outbox(), [])

    def staged_and_approved(self, item=ITEM):
        rec = self.led.stage("T-1", item)
        return rec, self.led.approve(rec["id"], "tester")

    # cases
    def test_item_file_edited_on_disk_after_approval_blocks_send(self):
        rec, aid = self.staged_and_approved()
        path = self.led.items / ("%s.json" % rec["id"])
        tampered = json.loads(path.read_text())
        tampered["item"]["body"] = "Different text than the approver saw."
        path.write_text(json.dumps(tampered))
        with self.assertRaisesRegex(ApprovalError, "content changed"):
            self.led.send(rec["id"], aid, self.pack)
        self.assert_nothing_sent()

    def test_allow_list_shrinks_after_approval_blocks_send(self):
        rec, aid = self.staged_and_approved()
        (self.pack.path / "targets.json").write_text(json.dumps({"allow": ["other@example.com"]}))
        with self.assertRaisesRegex(ApprovalError, "guards block send"):
            self.led.send(rec["id"], aid, self.pack)
        self.assert_nothing_sent()
        self.assertEqual(self.led.status(rec["id"]), "approved")

    def test_action_with_no_proof_is_not_recorded_as_sent(self):
        rec, aid = self.staged_and_approved()
        for empty in (None, {}):
            stub = _StubPack(self.pack, send_result=empty)
            with self.assertRaisesRegex(ApprovalError, "no proof"):
                self.led.send(rec["id"], aid, stub)
            self.assertEqual(stub.sends, 1)
        self.assert_nothing_sent()
        self.assertEqual(self.led.status(rec["id"]), "approved")

    def test_action_that_raises_is_not_recorded_as_sent(self):
        rec, aid = self.staged_and_approved()
        stub = _StubPack(self.pack, send_raises=RuntimeError("smtp down"))
        with self.assertRaisesRegex(RuntimeError, "smtp down"):
            self.led.send(rec["id"], aid, stub)
        self.assert_nothing_sent()

    def test_guards_run_before_the_action(self):
        rec, aid = self.staged_and_approved()
        rules = self.pack.data.setdefault("copy_rules", {})
        rules["banned_patterns"] = list(rules.get("banned_patterns", [])) + [r"\bnote\b"]
        stub = _StubPack(self.pack, send_result={"type": "file", "path": "x"})
        with self.assertRaisesRegex(ApprovalError, "banned pattern"):
            self.led.send(rec["id"], aid, stub)
        self.assertEqual(stub.sends, 0)
        self.assert_nothing_sent()

    def test_duplicated_grant_in_ledger_is_refused(self):
        rec, aid = self.staged_and_approved()
        grant = self.events("approved")[0]
        util.append_jsonl(self.led.ledger, grant)
        with self.assertRaisesRegex(ApprovalError, "duplicated"):
            self.led.check(rec["id"], aid)
        with self.assertRaises(ApprovalError):
            self.led.send(rec["id"], aid, self.pack)
        self.assert_nothing_sent()

    def test_unknown_item_is_refused(self):
        with self.assertRaisesRegex(ApprovalError, "unknown item"):
            self.led.approve("O-missing", "tester")
        with self.assertRaisesRegex(ApprovalError, "unknown item"):
            self.led.send("O-missing", "A-missing", self.pack)
        self.assert_nothing_sent()

    def test_record_sent_requires_proof(self):
        rec, aid = self.staged_and_approved()
        for empty in (None, {}):
            with self.assertRaises(ApprovalError):
                self.led.record_sent(rec["id"], aid, empty)
        self.assertEqual(self.events("sent"), [])

    def test_no_new_approval_after_sent_or_rejected(self):
        sent, aid = self.staged_and_approved()
        self.led.send(sent["id"], aid, self.pack)
        with self.assertRaisesRegex(ApprovalError, "already sent"):
            self.led.approve(sent["id"], "tester")

        rejected = self.led.stage("T-1", dict(ITEM, subject="Second"))
        self.led.reject(rejected["id"], "tester", "not now")
        with self.assertRaisesRegex(ApprovalError, "already rejected"):
            self.led.approve(rejected["id"], "tester")

    def test_pending_lists_only_undecided_items(self):
        waiting = self.led.stage("T-1", dict(ITEM, subject="Waiting"))
        approved, _ = self.staged_and_approved(dict(ITEM, subject="Approved"))
        rejected = self.led.stage("T-1", dict(ITEM, subject="Rejected"))
        self.led.reject(rejected["id"], "tester")
        sent, aid = self.staged_and_approved(dict(ITEM, subject="Sent"))
        self.led.send(sent["id"], aid, self.pack)
        self.assertEqual([r["id"] for r in self.led.pending()], [waiting["id"]])
        self.assertEqual(self.led.status(approved["id"]), "approved")
        self.assertEqual(self.led.status(rejected["id"]), "rejected")
        self.assertEqual(self.led.status(sent["id"]), "sent")


if __name__ == "__main__":
    unittest.main()
