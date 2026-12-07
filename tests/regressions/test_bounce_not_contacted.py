"""t1151u: a bounced address is not 'contacted', so a corrected address at the same domain may be used once.

Replays ABC Carpet: contact-7e8962a8@example.com bounced (550 5.1.1); the resend to
contact-df64c348@example.com must pass the relationship guard and the send-queue
duplicate check, and be the first staged send after the next cap reset.
"""
import csv
import datetime as dt
import json
import os
import unittest
from _rt import Base


LEDGER_FIELDS = ["sent_at_et", "to_norm", "subject_norm", "body_hash", "to", "subject",
                 "gmail_message_id", "thread_id", "source", "task", "status"]


def _write_ledger(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=LEDGER_FIELDS, delimiter="\t", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in LEDGER_FIELDS})


class BounceNotContacted(Base):
    def setUp(self):
        super().setUp()
        q = self.queue
        os.environ["SENT_LEDGER_PATH"] = str(q / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(q / "gmail-sent-index.tsv")
        os.environ["BOUNCED_ADDRESSES_PATH"] = str(q / "bounced-addresses.tsv")
        os.environ["RELATIONSHIP_PEOPLE_PATH"] = str(q / "missing-people.tsv")
        os.environ["RELATIONSHIP_INDEX_PATH"] = str(q / "missing-index.tsv")
        os.environ["SUPPRESSION_PATH"] = str(q / "suppression.tsv")
        os.environ["RELATIONSHIP_EXCLUSIONS_PATH"] = str(q / "missing-exclusions.txt")
        (q / "suppression.tsv").write_text("email\n")
        _write_ledger(q / "sent-ledger.tsv", [{
            "sent_at_et": "2026-11-22 12:09:54",
            "to_norm": "contact-7e8962a8@example.com",
            "subject_norm": "mobile slideshow tap target",
            "to": "contact-7e8962a8@example.com",
            "subject": "Mobile slideshow tap target",
            "gmail_message_id": "1a00000000000021",
            "thread_id": "1a00000000000021",
            "source": "gmail-sent",
            "task": "T-11914",
            "status": "sent",
        }])
        _write_ledger(q / "gmail-sent-index.tsv", [{
            "sent_at_et": "2026-11-22 12:09:54",
            "to_norm": "contact-7e8962a8@example.com",
            "subject_norm": "mobile slideshow tap target",
            "to": "contact-7e8962a8@example.com",
            "subject": "Mobile slideshow tap target",
            "gmail_message_id": "1a00000000000021",
            "status": "sent",
        }])
        import importlib
        import relationship_guard, send_queue, outreach_stager
        importlib.reload(relationship_guard)
        importlib.reload(send_queue)
        importlib.reload(outreach_stager)
        self.rg = relationship_guard
        self.sq = send_queue
        self.os = outreach_stager

    def test_bounce_unblocks_corrected_address_not_before_reset(self):
        # Before the bounce is recorded, the domain is blocked.
        self.assertFalse(self.rg.preflight_relationship(
            "contact-df64c348@example.com", company="ABC Carpet & Home"))
        self.rg.record_bounce(
            "contact-7e8962a8@example.com",
            bounced_at="2026-11-22 12:09:54",
            message_id="1a00000000000022",
            reason="550 5.1.1 The email address could not be found",
            subject="Mobile slideshow tap target",
        )
        self.assertIn("contact-7e8962a8@example.com", self.rg.bounced_emails())
        # Corrected address is allowed.
        self.assertTrue(self.rg.preflight_relationship(
            "contact-df64c348@example.com", company="ABC Carpet & Home"))
        # Same bounced address is no longer 'contacted', but we are not resending to it.
        emails, domains = self.os.already_contacted(self.queue)
        self.assertNotIn("contact-7e8962a8@example.com", emails)
        self.assertNotIn("abchome.com", domains)
        # A leftover T-10796 "skipped for cap" row for the dead address must not be restaged.
        d = self.queue.parent / "T-10796-ada-outreach-send-remaining-test"
        (d / "evidence").mkdir(parents=True)
        (d / "evidence" / "sends.tsv").write_text(
            "company\tdomain\tto\tstatus\tskip_reason\nABC Home\tabchome.com\contact-5221beb7@example.com\tskipped\tdaily-cap-reached\n")
        tos = [c["to"] for c in self.os.candidates(self.queue, self.queue.parent)]
        self.assertNotIn("contact-7e8962a8@example.com", tos)
        hits = self.sq.find_duplicates(
            "contact-df64c348@example.com",
            "Mobile slideshow tap target",
            "Hi ABC Home team,\n",
        )
        self.assertEqual(hits, [])

        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "outreach-priority.json").write_text(json.dumps({
            "items": [{
                "company": "ABC Carpet & Home",
                "domain": "abchome.com",
                "to": "contact-df64c348@example.com",
                "subject": "Mobile slideshow tap target",
                "source": "bounce-resend",
                "once": True,
                "body": "Hi ABC Home team,\n",
            }]
        }))
        # No artificial wait: a ready priority item is due immediately (Rodney t1153u/t1155u).
        now_due = self.os.priority_candidates(self.queue, dt.datetime(2026, 11, 23, 7, 30))
        self.assertEqual(now_due[0]["to"], "contact-df64c348@example.com")
        cands = self.os.candidates(self.queue, self.queue.parent, when=dt.datetime(2026, 11, 24, 0, 1))
        self.assertEqual(cands[0]["to"], "contact-df64c348@example.com")
        self.assertIn("Send once only", self.os.task_text(cands[:1], 1, "Nov 24 2026"))

        # After a successful send, the corrected address is contacted and must not go out again.
        _write_ledger(self.queue / "sent-ledger.tsv", [{
            "sent_at_et": "2026-11-24 00:01:00",
            "to_norm": "contact-df64c348@example.com",
            "to": "contact-df64c348@example.com",
            "subject": "Mobile slideshow tap target",
            "status": "sent",
        }])
        self.assertEqual(self.os.priority_candidates(self.queue, dt.datetime(2026, 11, 24, 0, 5)), [])
        self.assertFalse(self.rg.preflight_relationship(
            "contact-df64c348@example.com", company="ABC Carpet & Home"))


if __name__ == "__main__":
    unittest.main()
