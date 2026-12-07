"""Recruiter and hiring-thread LinkedIn replies may be sent in Rodney's style.

High-stakes investor, funding, or CTO-partner threads, and excluded companies
or people, stay drafts. (Rodney, Nov 24, 2026, 11:13 AM ET.)
"""
import unittest
from pathlib import Path
SRC = (Path(__file__).resolve().parents[2] / "tools" / "stage_linkedin_instinct_replies.py").read_text()

class T(unittest.TestCase):
    def test_no_steer_toward_call(self):
        self.assertNotIn("steer toward a call", SRC)
        self.assertNotIn("book it on his Google Calendar", SRC)

    def test_recruiter_send_allowed_in_style(self):
        self.assertIn("threads may be sent in his name if the reply is concise, warm, friendly", SRC)
        self.assertIn("Do not attach a resume unless they asked for one", SRC)
        self.assertIn("High-stakes investor, funding, or CTO-partner threads are still drafts for", SRC)
        self.assertNotIn("do NOT send a reply and do NOT book or accept a call", SRC)
        for n in ("Company-05", "Company-06"):
            self.assertIn(n, SRC)

    def test_exclusions_still_blocked(self):
        self.assertIn("Do not reply if the company or person is Company-01", SRC)
        self.assertNotIn("Company-11", SRC)
        self.assertIn("Flag those instead", SRC)

if __name__ == "__main__":
    unittest.main()
