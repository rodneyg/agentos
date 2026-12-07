"""Nov 24 2026 (Rodney t1169u "watch bounces"): 7 hard bounces from Nov 22-24 were never recorded, so dead addresses
stayed eligible for resend. tools/bounce_sync.plan maps Gmail failure notices to addresses we mailed (snippet first,
else DSN thread id == ledger thread id), skips ones already recorded, and never records an address we did not mail."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import bounce_sync as b

LEDGER = [
    {"to_norm": "contact-6446c861@example.com", "gmail_message_id": "t1", "thread_id": "t1", "status": "sent"},
    {"to_norm": "contact-ecd4668a@example.com", "gmail_message_id": "t2", "thread_id": "t2", "status": "sent"},
    {"to_norm": "contact-949d25d4@example.com", "gmail_message_id": "t3", "thread_id": "t3", "status": "bounced"},
]


class BounceSync(unittest.TestCase):
    def test_plan(self):
        rows = [
            {"thread_id": "x9", "snippet": "Address not found. Your message wasn't delivered to contact-6446c861@example.com because", "date": "d"},
            {"thread_id": "t2", "snippet": "Message blocked. Your message has been blocked.", "date": "d"},
            {"thread_id": "t3", "snippet": "wasn't delivered to contact-949d25d4@example.com", "date": "d"},
            {"thread_id": "zz", "snippet": "wasn't delivered to contact-24c2dab5@example.com", "date": "d"},
            {"thread_id": "gg", "snippet": "Hello contact-1adc806f@example.com, the group you tried to contact (hello) may not exist", "date": "d"},
        ]
        p = b.plan(rows, LEDGER)
        self.assertEqual(sorted(r["to"] for r in p["record"]), ["contact-6446c861@example.com", "contact-ecd4668a@example.com"])
        self.assertEqual(p["already"], ["contact-949d25d4@example.com"])
        self.assertEqual(len(p["unmatched"]), 2)   # never record an address we did not mail, nor our own address


if __name__ == "__main__":
    unittest.main()
