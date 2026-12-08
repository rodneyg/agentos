import datetime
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

    def test_same_recipient_is_blocked_after_a_send_on_the_same_et_day(self):
        first = self.led.stage("T-1", ITEM)
        first_aid = self.led.approve(first["id"], "tester")
        self.led.send(first["id"], first_aid, self.pack)

        second = self.led.stage("T-2", dict(ITEM, to="ME@example.com", subject="Different"))
        second_aid = self.led.approve(second["id"], "tester")
        with self.assertRaisesRegex(ApprovalError, "same-person second email the same day:"):
            self.led.check(second["id"], second_aid)

    def test_duplicate_guard_allows_different_recipient(self):
        first = self.led.stage("T-1", ITEM)
        first_aid = self.led.approve(first["id"], "tester")
        self.led.send(first["id"], first_aid, self.pack)

        second = self.led.stage("T-2", dict(ITEM, to="other@example.com"))
        second_aid = self.led.approve(second["id"], "tester")
        self.assertIsNotNone(self.led.check(second["id"], second_aid))

    def _prior_send(self, item, days_ago):
        rec = self.led.stage("T-0", item)
        at = util.iso(util.now() - datetime.timedelta(days=days_ago))
        util.append_jsonl(self.led.ledger, {"event": "sent", "item": rec["id"], "approval_id": "A-old",
                                            "proof": {"path": "x"}, "at": at})
        return rec

    def _approved(self, item):
        rec = self.led.stage("T-2", item)
        return rec["id"], self.led.approve(rec["id"], "tester")

    def test_legacy_recipient_subject_block_within_30_days(self):
        self._prior_send(ITEM, days_ago=3)
        iid, aid = self._approved(dict(ITEM, to="Me <ME@example.com>", body="A new body."))
        with self.assertRaisesRegex(ApprovalError, "^duplicate-blocked: recipient\\+subject .* me@example.com$"):
            self.led.check(iid, aid)

    def test_legacy_body_hash_block_within_30_days(self):
        self._prior_send(ITEM, days_ago=5)
        iid, aid = self._approved(dict(ITEM, subject="Totally different", body="  short   NOTE. "))
        with self.assertRaisesRegex(ApprovalError, "^duplicate-blocked: body-hash "):
            self.led.check(iid, aid)

    def test_reply_with_new_body_is_allowed_but_same_body_is_blocked(self):
        self._prior_send(ITEM, days_ago=2)
        iid, aid = self._approved(dict(ITEM, subject="Re: Hi", body="Following up."))
        self.assertIsNotNone(self.led.check(iid, aid))
        iid, aid = self._approved(dict(ITEM, subject="Re: Hi"))
        with self.assertRaisesRegex(ApprovalError, "^duplicate-blocked: body-hash "):
            self.led.check(iid, aid)

    def test_duplicate_window_ends_after_30_days(self):
        self._prior_send(ITEM, days_ago=31)
        iid, aid = self._approved(dict(ITEM))
        self.assertIsNotNone(self.led.check(iid, aid))

    def test_new_subject_and_body_to_same_recipient_on_another_day_is_allowed(self):
        self._prior_send(ITEM, days_ago=2)
        iid, aid = self._approved(dict(ITEM, subject="Quarterly update", body="Different note."))
        self.assertIsNotNone(self.led.check(iid, aid))

    def test_threaded_reply_may_go_out_the_same_day_with_a_new_body(self):
        self._prior_send(ITEM, days_ago=0)
        iid, aid = self._approved(dict(ITEM, subject="Re: Hi", body="Thanks, one more thing.", thread_id="th-1"))
        self.assertIsNotNone(self.led.check(iid, aid))
        iid, aid = self._approved(dict(ITEM, body="Thanks, one more thing.", reply=True))
        self.assertIsNotNone(self.led.check(iid, aid))

    def test_re_subject_alone_is_still_blocked_the_same_day(self):
        self._prior_send(ITEM, days_ago=0)
        iid, aid = self._approved(dict(ITEM, subject="Re: Hi", body="Following up."))
        with self.assertRaisesRegex(ApprovalError, "^same-person second email the same day: me@example.com$"):
            self.led.check(iid, aid)

    def test_threaded_reply_same_day_with_same_body_is_blocked(self):
        self._prior_send(ITEM, days_ago=0)
        iid, aid = self._approved(dict(ITEM, subject="Re: Hi", thread_id="th-1"))
        with self.assertRaisesRegex(ApprovalError, "^duplicate-blocked: body-hash "):
            self.led.check(iid, aid)

    def test_legacy_message_id_block_at_any_age_and_recipient(self):
        rec = self._prior_send(dict(ITEM, to="other@example.com"), days_ago=90)
        events = util.read_jsonl(self.led.ledger)
        assert events[-1]["item"] == rec["id"]
        util.append_jsonl(self.led.ledger, dict(events[-1], proof={"message_id": "<m-1@mail>"}, approval_id="A-mid"))
        iid, aid = self._approved(dict(ITEM, subject="New", body="New body.", message_id="<m-1@mail>"))
        with self.assertRaisesRegex(ApprovalError, "^duplicate-blocked: message-id .* <m-1@mail>$"):
            self.led.check(iid, aid)
        iid, aid = self._approved(dict(ITEM, subject="New", body="New body.", message_id="<m-2@mail>"))
        self.assertIsNotNone(self.led.check(iid, aid))

    def test_bounced_or_failed_prior_send_does_not_count(self):
        for event in ("bounced", "failed"):
            prior = self._prior_send(ITEM, days_ago=0)
            iid, aid = self._approved(dict(ITEM))
            with self.assertRaises(ApprovalError):
                self.led.check(iid, aid)
            self.led.record_undelivered(prior["id"], event, "mailer-daemon")
            self.assertIsNotNone(self.led.check(iid, aid))
        with self.assertRaisesRegex(ApprovalError, "undelivered event must be one of"):
            self.led.record_undelivered(prior["id"], "sent")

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
