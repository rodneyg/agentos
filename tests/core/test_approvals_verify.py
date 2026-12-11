import json
import unittest
from pathlib import Path

from _base import CoreCase
from core import util, verify
from core.approvals import ApprovalError, ApprovalLedger

ITEM = {"channel": "fake-email", "to": "me@example.com", "subject": "Hi", "body": "Short note."}


class ApprovalTests(CoreCase):
    def setUp(self):
        super().setUp()
        self.led = ApprovalLedger(self.cfg.state_dir)

    def test_send_needs_approval_and_is_single_use(self):
        rec = self.led.stage("T-1", ITEM)
        with self.assertRaises(ApprovalError):
            self.led.send(rec["id"], "A-made-up", self.pack)
        aid = self.led.approve(rec["id"], "tester")
        self.pack.actions.send = lambda item, pack, approval: {"type": "provider_message", "message_id": "msg-123"}
        proof = self.led.send(rec["id"], aid, self.pack)
        self.assertEqual(proof, {"type": "provider_message", "message_id": "msg-123"})
        with self.assertRaises(ApprovalError):
            self.led.send(rec["id"], aid, self.pack)

    def test_approval_bound_to_item_and_content(self):
        r1 = self.led.stage("T-1", ITEM)
        r2 = self.led.stage("T-1", dict(ITEM, subject="Other"))
        a1 = self.led.approve(r1["id"], "tester")
        with self.assertRaises(ApprovalError):
            self.led.send(r2["id"], a1, self.pack)
        with self.assertRaises(ApprovalError):
            self.led.check(r1["id"], a1, dict(ITEM, body="edited after approval"))

    def test_expired_approval_refused(self):
        rec = self.led.stage("T-1", ITEM)
        aid = self.led.approve(rec["id"], "tester", ttl_sec=-1)
        with self.assertRaises(ApprovalError):
            self.led.send(rec["id"], aid, self.pack)

    def test_guard_blocked_item_cannot_be_approved(self):
        bad = dict(ITEM, to="someone@else.test", body="call 555-123-4567 \u2014 now")
        reasons = self.pack.check_outbound(bad)
        self.assertTrue(any("em dash" in r for r in reasons))
        self.assertTrue(any("allow list" in r for r in reasons))
        self.assertTrue(any("phone" in r for r in reasons))
        rec = self.led.stage("T-1", bad, reasons)
        with self.assertRaises(ApprovalError):
            self.led.approve(rec["id"], "tester")

    def test_rejected_item_cannot_send(self):
        rec = self.led.stage("T-1", ITEM)
        aid = self.led.approve(rec["id"], "tester")
        self.led.reject(rec["id"], "tester")
        with self.assertRaises(ApprovalError):
            self.led.send(rec["id"], aid, self.pack)

    def test_send_rejects_file_and_missing_provider_message_id(self):
        for proof in ({"type": "file", "path": "out.eml"},
                      {"type": "provider_message", "message_id": "  "},
                      {"type": "provider_message", "message_id": 7}):
            rec = self.led.stage("T-1", ITEM)
            aid = self.led.approve(rec["id"], "tester")
            self.pack.actions.send = lambda item, pack, approval, proof=proof: proof
            with self.assertRaises(ApprovalError):
                self.led.send(rec["id"], aid, self.pack)
            self.assertEqual(self.led.status(rec["id"]), "approved")

    def test_corrupt_ledger_line_is_skipped_not_trusted(self):
        rec = self.led.stage("T-1", ITEM)
        with open(self.led.ledger, "a") as f:
            f.write("{not json\n")
        self.assertEqual(self.led.status(rec["id"]), "pending")


class VerifyTests(CoreCase):
    def wd(self, result=None, files=None):
        d = self.cfg.state_dir / "work" / "t"
        d.mkdir(parents=True, exist_ok=True)
        for k, v in (files or {}).items():
            (d / k).write_text(v)
        if result is not None:
            (d / "RESULT.json").write_text(result if isinstance(result, str) else json.dumps(result))
        return d

    def test_verdicts(self):
        self.assertEqual(verify.assess(self.wd())["verdict"], verify.FAIL)
        self.assertEqual(verify.assess(self.wd("{oops"))["verdict"], verify.FAIL)
        self.assertEqual(verify.assess(self.wd({"status": "BLOCKED", "blocker": "x"}))["verdict"], verify.BLOCKED)
        self.assertEqual(verify.assess(self.wd({"status": "SUCCESS"}))["verdict"], verify.EMPTY)
        self.assertEqual(verify.assess(self.wd({"status": "SUCCESS", "proof": [{"type": "file", "path": "nope.md"}]}))["verdict"], verify.FAIL)
        self.assertEqual(verify.assess(self.wd({"status": "SUCCESS", "proof": [{"type": "file", "path": "../../x"}]}))["verdict"], verify.FAIL)
        ok = self.wd({"status": "SUCCESS", "proof": [{"type": "file", "path": "out.md"}]}, {"out.md": "hi"})
        self.assertEqual(verify.assess(ok)["verdict"], verify.PASS)
        provider_ok = self.wd({"status": "SUCCESS", "proof": [{"type": "provider_message", "message_id": "m-1"}]})
        self.assertEqual(verify.assess(provider_ok)["verdict"], verify.PASS)
        for bad_proof in ({"type": "provider_message", "message_id": " "},
                          {"type": "provider_message", "message_id": 3}):
            bad = self.wd({"status": "SUCCESS", "proof": [bad_proof]})
            self.assertEqual(verify.assess(bad)["verdict"], verify.FAIL)
        self.assertEqual(verify.assess(self.wd({"status": "SUCCESS", "outbound": [ITEM]}))["verdict"], verify.FAIL)


if __name__ == "__main__":
    unittest.main()


class ExampleActionTests(CoreCase):
    def test_provider_callback_receipt_becomes_message_proof(self):
        from packs.example import actions
        proof = actions.send_with_provider(ITEM, self.pack, {"approval_id": "a"},
                                           lambda item, approval: {"message_id": " provider-9 "})
        self.assertEqual(proof, {"type": "provider_message", "message_id": "provider-9"})

    def test_example_action_refuses_without_provider_integration(self):
        from packs.example import actions
        with self.assertRaisesRegex(RuntimeError, "nothing was sent"):
            actions.send(ITEM, self.pack, {"approval_id": "a"})
        for result in (None, {}, {"message_id": " "}, {"message_id": 4}):
            with self.assertRaises(RuntimeError):
                actions.validate_provider_result(result)
