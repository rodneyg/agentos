"""Incident class: the same email sent twice (standing rule: never send an email twice).
Guard: send_queue.find_duplicates finds a prior send to the same recipient with a near-identical
subject or body (including a Re: prefix) inside 30 days, so cmd_check blocks the second send.
"""
import os
from _rt import Base, run


class DoubleSend(Base):
    def test_duplicate_detected(self):
        os.environ["SEND_QUEUE_PATH"] = str(self.queue / "send-queue.tsv")
        os.environ["SENT_LEDGER_PATH"] = str(self.queue / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.queue / "gmail-sent-index.tsv")
        os.environ["SEND_QUEUE_LOCK"] = str(self.queue / "send-queue.lock")
        import importlib, send_queue
        importlib.reload(send_queue)
        row = send_queue.ledger_row(to="Recruiter <hiring@example.com>", subject="Following up on the role",
                                    body="Hi, following up on my application.", message_id="m1", thread_id="t1",
                                    task="T-6801", source="test", status="sent",
                                    sent_at=send_queue.fmt_et(send_queue.now_et()))
        send_queue._upsert_ledger_and_index(row, also_index=True)
        hits = send_queue.find_duplicates("hiring@example.com", "Re: Following up on the role",
                                          "Hi, following up on my application.")
        self.assertTrue(hits, "a second send of the same follow-up must be caught")
        self.assertEqual(send_queue.find_duplicates("other@example.com", "Hello", "Different body"), [])


if __name__ == "__main__":
    run()
