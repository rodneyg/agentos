"""Rodney t1152u/t1155u: personal address and phone never leave in email or forms; no postal address is required;
the outreach cap is configurable; no holdback or future-dated gating remains."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base, TOOLS  # noqa: E402


class PrivacyGuard(Base):
    def setUp(self):
        super().setUp()
        for m in ("privacy_guard", "outreach_cap", "outreach_sender", "outreach_stager", "send_queue", "relationship_guard"):
            sys.modules.pop(m, None)
        import privacy_guard, outreach_cap, outreach_sender, outreach_stager  # noqa: E401
        self.pg, self.cap, self.sender, self.stager = privacy_guard, outreach_cap, outreach_sender, outreach_stager

    def test_blocks_address_and_phone(self):
        for text in ("123 Example Fixture Avenue\nExample City, CA 55555", "call 555-010-0100", "555-010-0100",
                     "I am at 123 Example Fixture Street", "Example City, CA 55555", "Postal address: 742 Example Fixture Road"):
            self.assertTrue(self.pg.find_pii(text, []), text)

    def test_clean_outreach_passes_and_whitelist_works(self):
        body = ("Hi Pacha Soap team,\n\nThe button is 20 pixels wide on 3 pages. $1,500 after checks.\n\nExample Owner Jr.\n"
                'https://www.linkedin.com/in/exampleowner\n\nReply "no thanks" and I won\'t follow up.')
        self.assertEqual(self.pg.find_pii(body, []), [])
        self.assertTrue(self.pg.find_pii("Ship to 12 Elm Street", []))
        self.assertEqual(self.pg.find_pii("Ship to 12 Elm Street", ["12 Elm Street"]), [])

    def test_templates_have_no_personal_details(self):
        tools = TOOLS
        for f in ("outreach_example_email.txt",):
            self.assertEqual(self.pg.find_pii((tools / f).read_text(), []), [], f)
        txt = self.stager.task_text([{"company": "X", "domain": "x.com", "to": "contact-381e9b6e@example.com"}], 1, "today")
        wl = self.pg.whitelist(TOOLS.parent / "config" / "privacy_whitelist.txt")
        self.assertEqual(self.pg.find_pii(txt, wl), [])
        # footer = opt-out line then the business street address from config (no company name)
        import business_footer
        lines = business_footer.address_lines(TOOLS.parent)
        self.assertTrue(lines)
        self.assertEqual(self.sender.CLOSE, business_footer.OPT_OUT + "\n\n" + "\n".join(lines))
        self.assertNotRegex(self.sender.CLOSE.lower(), r"llc|media|tech group")

    def test_sender_lint_blocks_address_but_not_missing_postal(self):
        body = ("Hi Acme team,\n\n" + "I ran a WCAG check on acme.com and found a small tap target on the mobile menu button. " * 4
                + "\n\nI can apply the fixes in a duplicate Shopify theme for $1,500, paid only after you confirm.\n\n"
                + "Example Owner Jr.\n\n" + self.sender.CLOSE)
        d = {"to": "contact-247235d7@example.com", "subject": "Mobile menu tap target", "body": body, "company": "Acme"}
        self.assertEqual(self.sender.lint(d), [])
        d2 = dict(d, body=body + "\n\n123 Example Fixture Avenue\nExample City, CA 55555")
        self.assertEqual(self.sender.lint(dict(d, body=body)), [])
        self.assertTrue(any("personal detail" in e for e in self.sender.lint(d2)))

    def test_send_queue_blocks_pii_and_allows_optout_only(self):
        import io
        import contextlib
        import send_queue as sq
        body_ok = "Hi X team,\n\nHello.\n\nExample Owner Jr.\n\n" + 'Reply "no thanks" and I won\'t follow up.'
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertTrue(sq.commercial_footer_allows({"commercial": "yes"}, body_ok))   # opt-out only is enough
            self.assertTrue(sq.preflight_privacy("Test subject", body_ok))
            bad = body_ok + "\n\n123 Example Fixture Avenue\nExample City, CA 55555"
            self.assertFalse(sq.preflight_privacy("Test subject", bad))
            self.assertFalse(sq.commercial_footer_allows({"commercial": "yes"}, "Hi X team,\n\nNo opt out here."))

    def test_business_address_whitelisted_home_still_blocked(self):
        import business_footer
        wl = self.pg.whitelist(TOOLS.parent / "config" / "privacy_whitelist.txt")
        footer = business_footer.close(TOOLS.parent)
        self.assertEqual(self.pg.find_pii(footer, wl), [])                      # business address passes
        self.assertTrue(self.pg.find_pii(footer, []))                            # and it is only allowed via the whitelist
        home = footer + "\n\n123 Example Fixture Avenue\nExample City, CA 55555"
        self.assertTrue(self.pg.find_pii(home, wl))                              # home address still fails
        self.assertTrue(self.pg.find_pii(footer + "\n555-010-0100", wl))        # phone still fails

    def test_cap_configurable_and_no_holdback(self):
        self.assertFalse(hasattr(self.stager, "holdback_today"))
        self.assertEqual(self.cap.daily_cap(self.queue), 80)
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "outreach-cap.json").write_text(json.dumps({"cap": 120}))
        self.assertEqual(self.cap.daily_cap(self.queue), 120)
        (self.queue / "state" / "outreach-cap.json").write_text(json.dumps({"cap": 9999}))
        self.assertEqual(self.cap.daily_cap(self.queue), self.cap.HARD_CEILING)
        os.environ["OUTREACH_DAILY_CAP"] = "30"
        try:
            self.assertEqual(self.cap.daily_cap(self.queue), 30)
        finally:
            os.environ.pop("OUTREACH_DAILY_CAP")

    def test_form_use_is_logged(self):
        p = self.queue / "state" / "personal-detail-use.tsv"
        self.pg.log_form_use("address", "acme.com/apply", "form requires street address", path=p)
        self.assertIn("form requires street address", p.read_text())


if __name__ == "__main__":
    unittest.main()
