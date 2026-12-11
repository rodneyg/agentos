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

    def test_same_recipient_same_et_day_is_blocked_with_legacy_reason(self):
        with patch("core.approvals.util.iso", return_value="2026-12-11T09:00:00-05:00"):
            first = self.led.stage("T-1", ITEM)
            second = self.led.stage("T-2", dict(ITEM, subject="Different subject"))

        self.assertEqual(first["block_reasons"], [])
        self.assertEqual(len(second["block_reasons"]), 1)
        self.assertTrue(second["block_reasons"][0].startswith(
            "same-person second email the same day: ledger "
        ))
        with self.assertRaisesRegex(ApprovalError, "same-person second email the same day"):
            self.led.approve(second["id"], "tester")

    def test_duplicate_guard_uses_et_calendar_day(self):
        with patch("core.approvals.util.iso", return_value="2026-12-11T23:30:00-05:00"):
            self.led.stage("T-1", ITEM)
        # 04:30 UTC on Dec 12 is still Dec 11 in Detroit.
        with patch("core.approvals.util.iso", return_value="2026-12-12T04:30:00+00:00"):
            same_et_day = self.led.stage("T-2", ITEM)
        with patch("core.approvals.util.iso", return_value="2026-12-12T05:30:00+00:00"):
            next_et_day = self.led.stage("T-3", ITEM)

        self.assertTrue(same_et_day["block_reasons"][0].startswith(
            "same-person second email the same day: ledger "
        ))
        self.assertEqual(next_et_day["block_reasons"], [])

    def test_rejected_item_does_not_block_same_day_recipient(self):
        with patch("core.approvals.util.iso", return_value="2026-12-11T09:00:00-05:00"):
            prior = self.led.stage("T-1", ITEM)
            self.led.reject(prior["id"], "tester")
            current = self.led.stage("T-2", ITEM)

        self.assertEqual(current["block_reasons"], [])

    def test_reply_can_follow_same_day_sent_item(self):
        with patch("core.approvals.util.iso", return_value="2026-12-11T09:00:00-05:00"):
            prior = self.led.stage("T-1", ITEM)
            aid = self.led.approve(prior["id"], "tester")
            self.led.record_sent(prior["id"], aid, {"message_id": "mock-1"})
            reply = self.led.stage("T-2", dict(ITEM, subject="Re: Hi", thread_id="thread-1"))

        self.assertEqual(reply["block_reasons"], [])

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
