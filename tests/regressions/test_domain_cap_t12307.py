"""T-12307 (Nov 23 2026): the Outreach reply watch staged a redirect task that mailed partnerships@ at a company already
contacted at hello@ (original T-12291). Non-commercial sends skip the relationship guard, so nothing capped the company.
send_queue.preflight_domain_cap limits new (non-reply) mail to DOMAIN_SEND_CAP addresses per company domain, for every path."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402

HDR = "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"


def row(to, subj="x", status="sent"):
    return f"2026-11-23 07:00\t{to}\t{subj}\t\t{to}\t{subj}\tid\tth\tgmail-sent\tT-1\t{status}\n"


class DomainCap(Base):
    def setUp(self):
        super().setUp()
        sys.modules.pop("send_queue", None)
        sys.modules.pop("relationship_guard", None)
        import send_queue as sq
        self.sq = sq
        self.led = Path(self.root) / "dc-ledger.tsv"
        os.environ["SENT_LEDGER_PATH"] = str(self.led)

    def tearDown(self):
        os.environ.pop("SENT_LEDGER_PATH", None)
        super().tearDown()

    def test_third_address_at_a_company_is_blocked_redirect_allowed(self):
        self.led.write_text(HDR + row("contact-ea199216@example.com"))
        self.assertTrue(self.sq.preflight_domain_cap("contact-15ce38ab@example.com", "Cookie Policy link label"))  # 1 original + 1 redirect
        self.led.write_text(HDR + row("contact-ea199216@example.com") + row("contact-15ce38ab@example.com"))
        self.assertFalse(self.sq.preflight_domain_cap("contact-36be9b81@example.com", "Cookie Policy link label"))       # third address
        self.assertTrue(self.sq.preflight_domain_cap("contact-36be9b81@example.com", "Re: Cookie Policy link label"))     # replies stay allowed
        self.assertFalse(self.sq.preflight_domain_cap("contact-44fbbc9e@example.com, contact-36be9b81@example.com", "x"))

    def test_other_domains_public_domains_and_pending_rows(self):
        self.led.write_text(HDR + row("contact-4d27bc3c@example.com") + row("contact-5f7e014d@example.com") + row("contact-5e6bfdfe@example.com") + row("contact-9b176611@example.com", status="pending"))
        self.assertTrue(self.sq.preflight_domain_cap("contact-08248d6a@example.com", "x"))
        self.assertTrue(self.sq.preflight_domain_cap("contact-367fabb1@example.com", "x"))
        self.assertTrue(self.sq.preflight_domain_cap("contact-0a083432@example.com", "x"))


if __name__ == "__main__":
    unittest.main()
