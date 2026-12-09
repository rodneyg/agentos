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

    def test_same_recipient_same_day_is_blocked_with_legacy_reason(self):
        first = self.led.stage("T-1", ITEM)
        second = self.led.stage("T-2", dict(ITEM, subject="A different subject"))
        self.assertEqual(first["block_reasons"], [])
        self.assertEqual(second["block_reasons"], [
            "same-person second email the same day: " + first["id"]
        ])
        with self.assertRaisesRegex(ApprovalError, "same-person second email the same day"):
            self.led.approve(second["id"], "tester")

    def test_same_day_guard_is_case_insensitive_and_per_recipient(self):
        self.led.stage("T-1", ITEM)
        other_recipient = self.led.stage("T-2", dict(ITEM, to="other@example.com"))
        self.assertEqual(other_recipient["block_reasons"], [])
        same_recipient = self.led.stage("T-3", dict(ITEM, to="ME@EXAMPLE.COM"))
        self.assertTrue(any("same-person second email the same day" in reason
                            for reason in same_recipient["block_reasons"]))

    def test_different_day_is_not_blocked(self):
        first = self.led.stage("T-1", ITEM)
        yesterday = (dt.datetime.fromisoformat(first["staged"]) - dt.timedelta(days=1)).isoformat()
        rec = self.led.get(first["id"])
        rec["staged"] = yesterday
        util.write_json(self.led.items / (first["id"] + ".json"), rec)
        second = self.led.stage("T-2", dict(ITEM, subject="Tomorrow"))
        self.assertEqual(second["block_reasons"], [])

    def test_fresh_threaded_reply_with_new_body_is_allowed_same_day(self):
        original = self.led.stage("T-1", ITEM)
        reply_item = dict(ITEM, subject="Re: Hi", body="A new reply", thread_id="thread-1")
        reply = self.led.stage("T-2", reply_item)
        self.assertEqual(original["block_reasons"], [])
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

    def test_dispatch_stages_duplicate_with_legacy_guard_reason(self):
        from core import dispatch
        from core.ticketqueue import TicketQueue

        self.led = ApprovalLedger(self.cfg.state_dir)
        q = TicketQueue(self.cfg.state_dir)
        fixed_now = "2026-12-08T12:00:00-05:00"
        original_iso = util.iso
        util.iso = lambda *_args, **_kwargs: fixed_now
        try:
            first = self.led.stage("T-1", ITEM)
            q.create("T-2", lane="default")
            def outbound(_name, _prompt, workdir, _ticket, _pack):
                (workdir / "RESULT.json").write_text(json.dumps({
                    "status": "SUCCESS", "proof": [{"type": "file", "path": "proof.txt"}],
                    "outbound": [dict(ITEM, subject="Different")]
                }))
                (workdir / "proof.txt").write_text("verified")
                return {"runner": "mock"}
            result = dispatch.run_once(self.cfg, self.pack, outbound)
        finally:
            util.iso = original_iso
        self.assertEqual(result["verdict"], "PASS")
        [staged] = result["outbound"]
        self.assertEqual(staged["blocked"], [
            "same-person second email the same day: " + first["id"]
        ])


if __name__ == "__main__":
    unittest.main()
