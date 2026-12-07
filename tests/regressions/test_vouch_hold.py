"""Nov 23 2026 7:48 AM ET: the Vouch landing page returned HTTP 402 (Vercel billing pause). No Vouch partner mail goes out
until the live page returns 200. send_queue.preflight_vouch_hold blocks any send that mentions Vouch while it does not."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


class VouchHold(Base):
    def setUp(self):
        super().setUp()
        sys.modules.pop("send_queue", None)
        import send_queue as sq
        self.sq = sq

    def tearDown(self):
        os.environ.pop("VOUCH_STATUS_OVERRIDE", None)
        super().tearDown()

    def test_blocked_while_not_200_and_allowed_when_up(self):
        os.environ["VOUCH_STATUS_OVERRIDE"] = "402"
        self.assertFalse(self.sq.preflight_vouch_hold("Vouch + Harmonic", "I made Vouch, a free Chrome extension"))
        self.assertFalse(self.sq.preflight_vouch_hold("Partnership", "try vouch for signatures"))
        self.assertTrue(self.sq.preflight_vouch_hold("Sponsoring Beat The Odds", "podcast sponsor offer"))   # unrelated mail unaffected
        os.environ["VOUCH_STATUS_OVERRIDE"] = "200"
        self.assertTrue(self.sq.preflight_vouch_hold("Vouch + Harmonic", "I made Vouch"))


if __name__ == "__main__":
    unittest.main()
