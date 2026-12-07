"""Nov 24 2026: reconcile Gmail Sent per message ID & thread, skip mailer-daemon bounces,
block resends of same message/body, and allow legitimate follow-up replies on a thread."""
import csv
import datetime as dt
import importlib
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo
from _rt import Base, run
import econ_refresh as er

ET = ZoneInfo("America/Detroit")
HDR = "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"


class SentReconcileAndFollowup1124(Base):
    def setUp(self):
        super().setUp()
        self._env = {k: os.environ.get(k) for k in ("SEND_QUEUE_PATH", "SENT_LEDGER_PATH", "GMAIL_SENT_INDEX_PATH", "SEND_QUEUE_LOCK")}
        os.environ["SEND_QUEUE_PATH"] = str(self.queue / "send-queue.tsv")
        os.environ["SENT_LEDGER_PATH"] = str(self.queue / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.queue / "gmail-sent-index.tsv")
        os.environ["SEND_QUEUE_LOCK"] = str(self.queue / "locks" / "send-queue.lock")
        (self.queue / "locks").mkdir(parents=True, exist_ok=True)
        import send_queue
        importlib.reload(send_queue)
        self._real_preflight_hol = send_queue.preflight_holiday
        send_queue.preflight_holiday = lambda *a, **k: True
        self.addCleanup(setattr, send_queue, "preflight_holiday", self._real_preflight_hol)
        self.sq = send_queue

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def test_blocks_exact_resend_allows_followup_on_same_thread(self):
        first = self.sq.ledger_row(
            to="contact-6bea0227@example.com",
            subject="Re: Intro to rodney",
            body="Hi Zach, I am free Mon Nov 30 at 12 PM ET.",
            message_id="1a00000000000012",
            thread_id="1a00000000000013",
            task="",
            source="gmail-sent-backfill",
            status="sent",
            sent_at="2026-11-24 14:47",
        )
        self.sq._upsert_ledger_and_index(first, also_index=True)

        # 1. Resending exact same message body on same thread (with or without Re:) must block
        self.assertTrue(
            self.sq.find_duplicates("contact-6bea0227@example.com", "Re: Intro to rodney", "Hi Zach, I am free Mon Nov 30 at 12 PM ET."),
            "exact same body on Re: reply must be blocked",
        )
        self.assertTrue(
            self.sq.find_duplicates("contact-6bea0227@example.com", "Intro to rodney", "Hi Zach, I am free Mon Nov 30 at 12 PM ET.", reply=True, thread_id="1a00000000000013"),
            "exact same body on --reply/--thread-id follow-up must be blocked",
        )
        self.assertTrue(
            self.sq.find_duplicates("contact-6bea0227@example.com", "Re: Intro to rodney", "Different body", message_id="1a00000000000012"),
            "same gmail_message_id must be blocked",
        )

        # 2. Legitimate follow-up reply on same thread with different body must be allowed (both Re: and --thread-id)
        self.assertEqual(
            self.sq.find_duplicates("contact-6bea0227@example.com", "Re: Intro to rodney", "Hi Zach, I have managed AWS, GCP, Docker, and Kubernetes in production."),
            [],
        )
        self.assertEqual(
            self.sq.find_duplicates("contact-6bea0227@example.com", "Intro to rodney", "Hi Zach, following up on AWS/GCP infra.", reply=True, thread_id="1a00000000000013"),
            [],
        )
        # 3. Non-reply duplicate (same subject, no Re:, no reply/thread_id) must still block
        self.assertTrue(
            self.sq.find_duplicates("contact-6bea0227@example.com", "Intro to rodney", "Totally different body"),
            "non-reply send with same subject must still block",
        )

    def test_cmd_check_passes_thread_id_and_reply_for_followup(self):
        first = self.sq.ledger_row(
            to="contact-ec792c38@example.com",
            subject="Company-18 Eng Role: Person-67 / Rodney",
            body="Hi Person-67, could we do 12:30 PM ET?",
            message_id="1a00000000000014",
            thread_id="1a00000000000014",
            task="",
            source="gmail-sent-backfill",
            status="sent",
            sent_at="2026-11-24 12:46",
        )
        self.sq._upsert_ledger_and_index(first, also_index=True)
        # Non-reply check on same subject blocks with exit 3
        self.assertEqual(self.sq.cmd_check("contact-ec792c38@example.com", "Company-18 Eng Role: Person-67 / Rodney", "Sounds great for 12:30 PM ET!"), 3)
        # Follow-up on thread (--thread-id or --reply) with different body clears duplicate guard (exit 0)
        self.assertEqual(
            self.sq.cmd_check("contact-ec792c38@example.com", "Company-18 Eng Role: Person-67 / Rodney", "Sounds great for 12:30 PM ET!", reply=True, thread_id="1a00000000000014"),
            0,
        )
        # Follow-up on thread with identical body still blocks with exit 3
        self.assertEqual(
            self.sq.cmd_check("contact-ec792c38@example.com", "Company-18 Eng Role: Person-67 / Rodney", "Hi Person-67, could we do 12:30 PM ET?", reply=True, thread_id="1a00000000000014"),
            3,
        )
        # Matching gmail_message_id blocks even with a different body and --reply/--thread-id
        self.assertEqual(
            self.sq.cmd_check("contact-ec792c38@example.com", "Company-18 Eng Role: Person-67 / Rodney", "Different body", reply=True, thread_id="1a00000000000014", message_id="1a00000000000014"),
            3,
        )

    def test_sent_backfill_records_followup_on_same_thread_and_skips_mailer_daemon(self):
        (self.queue / "sent-ledger.tsv").write_text(
            HDR + "2026-11-24 17:39\contact-a1a19401@example.com\trodney <> person-68 (greptile)\t\contact-a1a19401@example.com\tRe: Rodney <> Person-68 (Greptile)\t1a00000000000015\t1a00000000000016\tgmail-sent-backfill\t\tsent\n"
        )
        rows = [
            {
                "id": "1a00000000000016",
                "thread_id": "1a00000000000016",
                "message_id": "1a00000000000017",
                "senders": [{"email": "contact-4964d05a@example.com"}, {"email": "contact-1adc806f@example.com", "name": "me"}],
                "subject": "Re: Rodney <> Person-68 (Greptile)",
                "date": "Tue, Nov 24, 2026, 7:23\u202fPM",
                "body": "No worries, thanks for the heads up Person-68.",
            },
            {
                "id": "1a00000000000018",
                "senders": [{"email": "contact-1adc806f@example.com", "name": "me"}, {"email": "contact-b85e2156@example.com"}],
                "subject": "Delivery Status Notification (Failure)",
                "date": "Tue, Nov 24, 2026, 12:24\u202fAM",
            },
        ]
        (er.inputs_dir(self.queue) / "gmail-days.json").write_text(json.dumps({"days": {"2026-11-24": {"sent": {"complete": True, "rows": rows}}}}))
        now = dt.datetime(2026, 11, 24, 20, 20, tzinfo=ET)
        added = er.sent_backfill(self.queue, now)
        self.assertEqual(added, 1)
        ledger = list(csv.DictReader((self.queue / "sent-ledger.tsv").open(), delimiter="\t"))
        self.assertEqual(len(ledger), 2)
        self.assertEqual(ledger[1]["gmail_message_id"], "1a00000000000017")
        self.assertEqual(ledger[1]["thread_id"], "1a00000000000016")
        self.assertTrue(ledger[1]["body_hash"])
        self.assertFalse(any(r["to_norm"] == "contact-b85e2156@example.com" for r in ledger))
        self.assertEqual(er.sent_backfill(self.queue, now), 0)


if __name__ == "__main__":
    run()
