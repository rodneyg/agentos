import json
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

    def test_corrupt_ledger_line_is_skipped_not_trusted(self):
        rec = self.led.stage("T-1", ITEM)
        with open(self.led.ledger, "a") as f:
            f.write("{not json\n")
        self.assertEqual(self.led.status(rec["id"]), "pending")

    def test_daily_duplicate_blocks_overlapping_recipient_and_names_peer(self):
        with patch("core.approvals.util.iso", return_value="2026-12-12T09:00:00-05:00"):
            first = self.led.stage("T-1", dict(ITEM, to="One <me@example.com>, other@example.com", subject="First"))
        with patch("core.approvals.util.iso", return_value="2026-12-12T10:00:00-05:00"):
            second = self.led.stage("T-2", dict(ITEM, to="ME@example.com", subject="Second"))
        self.assertEqual(first["block_reasons"], [])
        self.assertIn("same-person second email the same day: First", second["block_reasons"])
        with self.assertRaisesRegex(ApprovalError, "blocked by guards"):
            self.led.approve(second["id"], "tester")

    def test_daily_duplicate_allows_different_recipient(self):
        with patch("core.approvals.util.iso", return_value="2026-12-12T09:00:00-05:00"):
            self.led.stage("T-1", ITEM)
            other = self.led.stage("T-2", dict(ITEM, to="other@example.com"))
        self.assertEqual(other["block_reasons"], [])

    def test_daily_duplicate_uses_et_calendar_day(self):
        with patch("core.approvals.util.iso", return_value="2026-12-12T04:30:00Z"):
            prior = self.led.stage("T-1", ITEM)
        # 04:30Z is still the previous calendar day in Detroit (23:30 EST).
        prior["staged"] = "2026-12-12T04:30:00+00:00"
        util.write_json(self.led.items / (prior["id"] + ".json"), prior)
        with patch("core.approvals.util.iso", return_value="2026-12-12T00:30:00-05:00"):
            current = self.led.stage("T-2", dict(ITEM, subject="Next ET day"))
        self.assertEqual(current["block_reasons"], [])

    def test_daily_duplicate_ignores_rejected_peer(self):
        with patch("core.approvals.util.iso", return_value="2026-12-12T09:00:00-05:00"):
            prior = self.led.stage("T-1", ITEM)
        self.led.reject(prior["id"], "tester")
        with patch("core.approvals.util.iso", return_value="2026-12-12T10:00:00-05:00"):
            current = self.led.stage("T-2", dict(ITEM, subject="Replacement"))
        self.assertEqual(current["block_reasons"], [])

    def test_threaded_reply_blocks_unsent_peer_but_allows_sent_peer(self):
        with patch("core.approvals.util.iso", return_value="2026-12-12T09:00:00-05:00"):
            pending = self.led.stage("T-1", ITEM)
            blocked_reply = self.led.stage("T-2", dict(ITEM, subject="Re: Hi", thread_id="thread-1"))
        self.assertTrue(any(reason.startswith("same-person second email") for reason in blocked_reply["block_reasons"]))
        self.led.reject(blocked_reply["id"], "tester")
        self.led.record_sent(pending["id"], "A-proof", {"message_id": "m-1"})
        with patch("core.approvals.util.iso", return_value="2026-12-12T10:00:00-05:00"):
            reply = self.led.stage("T-3", dict(ITEM, subject="Re: Hi", thread_id="thread-1"))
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
