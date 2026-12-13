import datetime as dt
import json
import unittest
from unittest.mock import patch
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
        proof = self.led.send(rec["id"], aid, self.pack)
        self.assertTrue(Path(proof["path"]).exists())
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

    def test_corrupt_ledger_line_is_skipped_not_trusted(self):
        rec = self.led.stage("T-1", ITEM)
        with open(self.led.ledger, "a") as f:
            f.write("{not json\n")
        self.assertEqual(self.led.status(rec["id"]), "pending")

    def test_same_recipient_is_blocked_after_a_send_on_the_same_day(self):
        first = self.led.stage("T-1", ITEM)
        first_approval = self.led.approve(first["id"], "tester")
        self.led.send(first["id"], first_approval, self.pack)
        second = self.led.stage("T-2", dict(ITEM, to="ME@example.com", subject="Another note"))
        second_approval = self.led.approve(second["id"], "tester")
        with self.assertRaisesRegex(ApprovalError, "recipient already sent to today"):
            self.led.send(second["id"], second_approval, self.pack)

    def test_daily_guard_allows_the_same_recipient_on_a_later_local_day(self):
        first = self.led.stage("T-1", ITEM)
        first_approval = self.led.approve(first["id"], "tester")
        self.led.send(first["id"], first_approval, self.pack)
        second = self.led.stage("T-2", dict(ITEM, subject="Tomorrow"))
        second_approval = self.led.approve(second["id"], "tester", ttl_sec=3 * 24 * 3600)
        tomorrow = util.now() + dt.timedelta(days=1)
        with patch("core.approvals.util.now", return_value=tomorrow):
            proof = self.led.send(second["id"], second_approval, self.pack)
        self.assertTrue(Path(proof["path"]).exists())

    def test_legacy_sent_event_uses_staged_item_to_check_recipient(self):
        first = self.led.stage("T-1", ITEM)
        util.append_jsonl(self.led.ledger, {
            "event": "sent", "item": first["id"], "approval_id": "A-legacy",
            "proof": {"legacy": True}, "at": util.iso(),
        })
        second = self.led.stage("T-2", dict(ITEM, subject="Another note"))
        second_approval = self.led.approve(second["id"], "tester")
        with self.assertRaisesRegex(ApprovalError, "recipient already sent to today"):
            self.led.send(second["id"], second_approval, self.pack)

    def test_daily_guard_fails_closed_on_malformed_ledger_history(self):
        rec = self.led.stage("T-1", ITEM)
        approval = self.led.approve(rec["id"], "tester")
        with open(self.led.ledger, "a") as f:
            f.write("{not json\n")
        with self.assertRaisesRegex(ApprovalError, "approval ledger is unreadable"):
            self.led.send(rec["id"], approval, self.pack)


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
        self.assertEqual(verify.assess(self.wd({"status": "SUCCESS", "outbound": [ITEM]}))["verdict"], verify.FAIL)


if __name__ == "__main__":
    unittest.main()
