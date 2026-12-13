import json
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from _base import CoreCase
from core import util, verify
from core.approvals import ApprovalError, ApprovalLedger

ITEM = {"channel": "fake-email", "to": "me@example.com", "subject": "Hi", "body": "Short note."}
ET = ZoneInfo("America/Detroit")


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

    def test_same_person_second_email_same_day_reproduces_legacy_block_reason(self):
        today = datetime(2026, 12, 13, 8, 0, tzinfo=ET)
        with patch("core.approvals.util.now", return_value=today):
            first = self.led.stage("T-1", ITEM)
            later = self.led.stage("T-2", dict(ITEM, subject="A different subject", body="A different note."))
            aid = self.led.approve(first["id"], "tester")
        self.assertEqual(later["block_reasons"][0].split(":", 1)[0],
                         "same-person second email the same day")
        with self.assertRaisesRegex(ApprovalError, "same-person second email the same day"):
            self.led.approve(later["id"], "tester")

    def test_daily_duplicate_is_per_recipient_and_et_calendar_day(self):
        with patch("core.approvals.util.now", return_value=datetime(2026, 12, 13, 23, 50, tzinfo=ET)):
            first = self.led.stage("T-1", ITEM)
        with patch("core.approvals.util.now", return_value=datetime(2026, 12, 14, 0, 10, tzinfo=ET)):
            next_day = self.led.stage("T-2", dict(ITEM, subject="Next day"))
            other_person = self.led.stage("T-3", dict(ITEM, to="other@example.com"))
        self.assertEqual(next_day["block_reasons"], [])
        self.assertEqual(other_person["block_reasons"], [])

    def test_scheduled_recipients_share_the_same_et_day_across_utc_midnight(self):
        with patch("core.approvals.util.now", return_value=datetime(2026, 12, 13, 20, 0, tzinfo=ET)):
            first = self.led.stage("T-1", dict(ITEM, send_at_et="2026-12-14T02:00:00Z"))
            later = self.led.stage("T-2", dict(ITEM, subject="Later", send_at_et="2026-12-14T04:00:00Z"))
        self.assertEqual(first["block_reasons"], [])
        self.assertIn("same-person second email the same day", later["block_reasons"][0])

    def test_rejected_item_does_not_reserve_the_recipient_day(self):
        with patch("core.approvals.util.now", return_value=datetime(2026, 12, 13, 8, 0, tzinfo=ET)):
            first = self.led.stage("T-1", ITEM)
            self.led.reject(first["id"], "tester")
            next_item = self.led.stage("T-2", dict(ITEM, subject="Replacement"))
        self.assertEqual(next_item["block_reasons"], [])

    def test_send_rechecks_daily_duplicate_after_midnight(self):
        with patch("core.approvals.util.now", return_value=datetime(2026, 12, 12, 23, 50, tzinfo=ET)):
            first = self.led.stage("T-1", ITEM)
            first_aid = self.led.approve(first["id"], "tester")
        with patch("core.approvals.util.now", return_value=datetime(2026, 12, 13, 0, 10, tzinfo=ET)):
            later = self.led.stage("T-2", dict(ITEM, subject="Next day"))
            later_aid = self.led.approve(later["id"], "tester")
            self.led.send(later["id"], later_aid, self.pack)
            with self.assertRaisesRegex(ApprovalError, "same-person second email the same day"):
                self.led.send(first["id"], first_aid, self.pack)

    def test_threaded_reply_may_follow_a_sent_item_same_day(self):
        with patch("core.approvals.util.now", return_value=datetime(2026, 12, 13, 8, 0, tzinfo=ET)):
            first = self.led.stage("T-1", ITEM)
            aid = self.led.approve(first["id"], "tester")
            self.led.send(first["id"], aid, self.pack)
            reply = self.led.stage("T-2", dict(ITEM, subject="Re: Hi", body="A follow-up.",
                                                reply=True, thread_id="thread-1"))
        self.assertEqual(reply["block_reasons"], [])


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
