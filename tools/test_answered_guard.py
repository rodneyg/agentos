#!/usr/bin/env python3
"""Dec 4 2026: an answer with no open question (Pat) and an intro thank-you (Sam) are not replies owed."""
from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import email_reply_sla as E  # noqa: E402

ET = ZoneInfo("America/Detroit")
MAIL = "n%sexample.org" % chr(64)
OURS = "Hi Pat, would I need my own insurance and references, or would the bidder's be enough? Thanks, Rodney"
ANSWER = "Hello Rodney Your contract will be with the prime. We require a contractual agreement and insurance from the awarded company not its subcontractors. Pat Example Senior Buyer"


class Answered(unittest.TestCase):
    def test_answer_to_our_question_with_no_ask_is_not_owed(self):
        self.assertTrue(E.answers_our_question(ANSWER, OURS))

    def test_their_question_back_keeps_it_owed(self):
        self.assertFalse(E.answers_our_question(ANSWER + " Can you send the references?", OURS))
        self.assertFalse(E.answers_our_question("Which bidder is this for?", OURS))

    def test_our_statement_is_not_a_question_so_courtesy_rule_still_applies(self):
        self.assertFalse(E.answers_our_question("Thanks, will ping the team.", "Hey, connecting you two as promised."))

    def test_quoted_text_does_not_count_as_their_question(self):
        quoted = ANSWER + " -----Original Message----- From: Rodney Sent: Thursday Subject: x would I need insurance?"
        self.assertTrue(E.answers_our_question(quoted, OURS))

    def test_intro_handoff(self):
        self.assertTrue(E.is_intro_handoff("Rodney - thanks for connecting us. Moving you to BCC. Hi Lee, great to connect"))
        self.assertFalse(E.is_intro_handoff("Thanks Rodney, can you send your CV?"))

    def test_reconcile_closes_answered_row(self):
        now = dt.datetime(2026, 12, 4, 21, 0, tzinfo=ET)
        row = {"status": "escalated", "last_from_them": "2026-12-03 15:53:00 ET", "thread_id": "T1", "person": "Pat", "email": MAIL,
               "company": "X", "notes": "courtesy reply owed", "proposed_reply": "Thanks", "route": "r", "owner": "send-allowed"}
        sent = [{"thread_id": "T1", "at": dt.datetime(2026, 12, 3, 8, 27, tzinfo=ET), "to": {MAIL}, "subject": "q", "snippet": OURS}]
        out = E.reconcile_full_context([row], Path("/nonexistent"), {"T1": {"snippet": ANSWER}}, {"events": []}, now, sent_all=sent)
        self.assertEqual(out[0]["status"], "no-action")
        self.assertEqual(out[0]["proposed_reply"], "")


if __name__ == "__main__":
    unittest.main()
