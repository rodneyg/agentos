import json
import datetime as dt
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def _mark_sent(self, item, at=None):
        rec = self.led.stage("T-prior", item)
        self.led.approve(rec["id"], "tester")
        util.append_jsonl(self.led.ledger, {"event": "sent", "item": rec["id"],
                                            "approval_id": "A-prior", "proof": {"id": "test"},
                                            "at": at or util.iso()})
        return rec

    def test_same_recipient_same_et_day_blocks_with_legacy_reason(self):
        with patch("core.approvals.util.now", return_value=dt.datetime.fromisoformat("2026-12-08T12:00:00-05:00")):
            self._mark_sent(ITEM, "2026-12-08T09:00:00-05:00")
            rec = self.led.stage("T-next", dict(ITEM, subject="Another note"))
            aid = self.led.approve(rec["id"], "tester")
            with self.assertRaisesRegex(ApprovalError, "same-person second email the same day:"):
                self.led.check(rec["id"], aid)
            with self.assertRaisesRegex(ApprovalError, "same-person second email the same day:"):
                self.led.check(rec["id"], aid, dict(rec["item"], thread_id="unapproved-thread"))

    def test_duplicate_guard_allows_other_recipient_and_prior_day(self):
        with patch("core.approvals.util.now", return_value=dt.datetime.fromisoformat("2026-12-08T12:00:00-05:00")):
            self._mark_sent(ITEM, "2026-12-07T23:59:00-05:00")
            prior_day = self.led.stage("T-next", dict(ITEM, subject="Another note"))
            prior_aid = self.led.approve(prior_day["id"], "tester")
            self.led.check(prior_day["id"], prior_aid)
        other = self.led.stage("T-next", dict(ITEM, to="other@example.com", subject="Another note"))
        other_aid = self.led.approve(other["id"], "tester")
        self.led.check(other["id"], other_aid)

    def test_duplicate_guard_allows_threaded_reply_and_skips_failed_send(self):
        with patch("core.approvals.util.now", return_value=dt.datetime.fromisoformat("2026-12-08T12:00:00-05:00")):
            sent = self._mark_sent(ITEM, "2026-12-08T09:00:00-05:00")
            reply_item = dict(ITEM, subject="Re: Hi", thread_id="thread-1")
            reply = self.led.stage("T-reply", reply_item)
            reply_aid = self.led.approve(reply["id"], "tester")
            self.led.check(reply["id"], reply_aid)

        failed = self.led.stage("T-failed", dict(ITEM, subject="Failed attempt"))
        failed["status"] = "failed"
        util.write_json(self.led.items / (failed["id"] + ".json"), failed)
        util.append_jsonl(self.led.ledger, {"event": "sent", "item": failed["id"],
                                            "approval_id": "A-failed", "at": util.iso()})
        sent["status"] = "failed"
        util.write_json(self.led.items / (sent["id"] + ".json"), sent)
        with patch("core.approvals.util.now", return_value=dt.datetime.fromisoformat("2026-12-08T12:00:00-05:00")):
            candidate = self.led.stage("T-next", dict(ITEM, subject="Fresh attempt"))
            candidate_aid = self.led.approve(candidate["id"], "tester")
            self.led.check(candidate["id"], candidate_aid)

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
