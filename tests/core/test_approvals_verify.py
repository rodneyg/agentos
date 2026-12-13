import json
import datetime as dt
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

    def test_same_recipient_sent_today_is_blocked_with_legacy_reason(self):
        first = self.led.stage("T-1", ITEM)
        first_approval = self.led.approve(first["id"], "tester")
        self.led.send(first["id"], first_approval, self.pack)

        second = self.led.stage("T-2", dict(ITEM, subject="Another note"))
        second_approval = self.led.approve(second["id"], "tester")
        with self.assertRaisesRegex(
            ApprovalError, r"same-person second email the same day: me@example\.com"
        ):
            self.led.check(second["id"], second_approval)

    def test_different_recipient_and_next_day_are_allowed(self):
        first = self.led.stage("T-1", ITEM)
        first_approval = self.led.approve(first["id"], "tester")
        self.led.send(first["id"], first_approval, self.pack)

        other = self.led.stage("T-2", dict(ITEM, to="other@example.com"))
        other_approval = self.led.approve(other["id"], "tester")
        self.led.check(other["id"], other_approval)

        sent = next(e for e in util.read_jsonl(self.led.ledger) if e.get("event") == "sent")
        old = dt.datetime.fromisoformat(sent["at"]) - dt.timedelta(days=1)
        events = util.read_jsonl(self.led.ledger)
        next(e for e in events if e.get("event") == "sent")["at"] = old.isoformat(timespec="seconds")
        self.led.ledger.write_text("".join(json.dumps(e) + "\n" for e in events))
        repeat = self.led.stage("T-3", dict(ITEM, subject="Next day"))
        repeat_approval = self.led.approve(repeat["id"], "tester")
        self.led.check(repeat["id"], repeat_approval)

    def test_corrupt_sent_item_fails_closed(self):
        self.led.ledger.write_text(json.dumps({"event": "sent", "item": "O-missing", "at": util.iso()}) + "\n")
        rec = self.led.stage("T-1", ITEM)
        aid = self.led.approve(rec["id"], "tester")
        with self.assertRaisesRegex(ApprovalError, "unreadable item"):
            self.led.check(rec["id"], aid)

    def test_corrupt_sent_timestamp_fails_closed(self):
        self.led.ledger.write_text(json.dumps({"event": "sent", "item": "O-prior", "at": "not-a-time"}) + "\n")
        rec = self.led.stage("T-1", ITEM)
        aid = self.led.approve(rec["id"], "tester")
        with self.assertRaisesRegex(ApprovalError, "unreadable timestamp"):
            self.led.check(rec["id"], aid)

    def test_naive_sent_timestamp_fails_closed(self):
        self.led.ledger.write_text(json.dumps({"event": "sent", "item": "O-prior", "at": "2026-12-13T10:00:00"}) + "\n")
        rec = self.led.stage("T-1", ITEM)
        aid = self.led.approve(rec["id"], "tester")
        with self.assertRaisesRegex(ApprovalError, "unreadable timestamp"):
            self.led.check(rec["id"], aid)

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
