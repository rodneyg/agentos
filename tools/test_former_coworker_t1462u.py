#!/usr/bin/env python3
"""t1461u/t1462u: former-coworker contact is blocked only for FormerCo and PartnerCo.

A DM or email to a Company-25 coworker must pass. A LinkedIn comment on a Company-25 coworker's
post must pass. DMs and comments to FormerCo or PartnerCo coworkers are blocked.
A former-coworker flag-only row must not be raised as Needs Rodney, even when the
person now works at an active-interview company.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if TOOLS.name == "regressions":
    AQ = TOOLS.parents[1]
    TOOLS = AQ / "tools"
else:
    AQ = TOOLS.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import contact_send_guard as csg  # noqa: E402
import needs_rodney_guard as nrg  # noqa: E402
import policy  # noqa: E402


# Known-good cold email from tests/regressions/test_policy_paths_t1392u.py, so the
# copy gate is not the thing under test.
GOOD_BODY = (
    "Hi Pat,\n"
    "Happy Holidays! Hope you're well.\n\n"
    "Saw Acme raised a Series A last week and is hiring two checkout engineers. I fix checkout "
    "drop-off for Shopify stores: a 5-day audit plus fixes for $299, delivered as a pull request.\n\n"
    "Worth a look?\n\nRodney"
)
GOOD_META = {
    "company": "Acme",
    "recipient": {"name": "Pat Lee", "title": "CTO", "title_source_url": "https://acme.io/team"},
    "offer": {"summary": "5-day checkout audit plus fixes, delivered as a pull request", "price_usd": 299},
    "facts": [{"text": "Acme raised a Series A last week", "url": "https://techcrunch.com/acme-series-a"}],
}


def _action(kind: str, **over):
    a = {
        "kind": kind,
        "to": over.pop("to", "contact-20d50ca5@example.com"),
        "name": over.pop("name", "Pat Lee"),
        "company": over.pop("company", "Acme"),
        "subject": over.pop("subject", "Checkout drop-off - Pat"),
        "body": over.pop("body", GOOD_BODY if kind == "email" else "Good to hear from you, hope you're well."),
        "when": over.pop("when", "2026-12-01T10:00:00-05:00"),
        "caller": over.pop("caller", "test_former_coworker_t1462u"),
        "meta": over.pop("meta", GOOD_META),
    }
    a.update(over)
    return a


class FormerCoworkerPolicy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name)
        os.environ["AQ_POLICY_CALLER"] = "test_former_coworker_t1462u"

    def tearDown(self):
        os.environ.pop("AQ_POLICY_CALLER", None)
        self.tmp.cleanup()

    def _c(self, kind, **over):
        a = _action(kind, queue=str(self.queue), **over)
        return policy.check(a, log=False)

    def test_company_25_email_to_former_coworker_is_not_blocked(self):
        d = self._c("email", past_employer="Company-25", company="Acme", name="Pat Lee", to="contact-20d50ca5@example.com")
        self.assertNotEqual(d.verdict, "block", d)
        self.assertNotEqual(d.rule, "recipient", d)
        self.assertEqual(d.verdict, "allow", d)

    def test_company_25_dm_to_former_coworker_is_not_blocked(self):
        d = self._c("linkedin_dm", past_employer="Company-25", company="Samsara",
                    body="Good to hear from you, hope you're well.")
        self.assertEqual(d.verdict, "allow", d)

    def test_company_25_linkedin_comment_is_not_blocked(self):
        d = self._c("linkedin_comment", past_employer="Company-25", company="Disney",
                    name="Person-65", to="",
                    body="Nice work on this launch.")
        self.assertEqual(d.verdict, "allow", d)
        self.assertNotEqual(d.rule, "unknown-kind", d)

    def test_formerco_dm_is_blocked(self):
        d = self._c("linkedin_dm", name="Gyre Renwick", company="FormerCo",
                    past_employer="FormerCo", to="gyre@example.com",
                    body="Good to hear from you.")
        self.assertEqual(d.verdict, "block", d)
        self.assertEqual(d.rule, "recipient", d)
        self.assertIn("formerco", d.reason.lower())

    def test_formerco_comment_is_blocked(self):
        d = self._c("linkedin_comment", name="Gyre Renwick", company="OtherCo",
                    past_employer="FormerCo", to="",
                    body="Nice work on this launch.")
        self.assertEqual((d.verdict, d.rule), ("block", "recipient"), d)

    def test_partnerco_dm_and_comment_are_blocked(self):
        dm = self._c("linkedin_dm", name="Alex", company="PartnerCo",
                     past_employer="PartnerCo", to="contact-78844d73@example.com",
                     body="Good to hear from you.")
        self.assertEqual(dm.verdict, "block", dm)
        comment = self._c("linkedin_comment", name="Alex", company="PartnerCo",
                          past_employer="PartnerCo", to="",
                          body="Nice work on this launch.")
        self.assertEqual(comment.verdict, "block", comment)

    def test_jacob_and_eric_still_blocked(self):
        j = self._c("email", name="Person-02", company="Acme", past_employer="Company-25")
        self.assertEqual(j.verdict, "block", j)
        e = self._c("email", name="Person-01", company="FormerCo", past_employer="FormerCo")
        self.assertEqual(e.verdict, "block", e)


class FormerCoworkerGuard(unittest.TestCase):
    def test_company_25_past_employer_is_not_always_blocked(self):
        self.assertIsNone(csg.always_block_reason("person-42@example.com", name="Person-42",
                                                  company="Company-08 Health", past_employer="Company-25"))
        self.assertIsNone(csg.blocked("person-42@example.com", name="Person-42",
                                      company="Acme", past_employer="Company-25"))

    def test_formerco_past_employer_is_always_blocked_even_at_other_company(self):
        reason = csg.always_block_reason("contact-f824e34f@example.com", name="Person-61",
                                         company="Google", past_employer="FormerCo")
        self.assertIsNotNone(reason)
        self.assertIn("formerco", reason.lower())

    def test_flag_only_person_42_at_company_08_is_not_needs_rodney(self):
        d = nrg.classify(
            "Former-coworker flag only: Person-42, old-employer, not contacted",
            "LinkedIn social check-in from a former Company-25 coworker now at Company-08 Health. "
            "No role or proposed reply, and no decision requested.",
        )
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "former_coworker_flag")
        self.assertNotEqual(d.reason, "active_interview_company")

    def test_old_employer_not_contacted_wording_is_rejected(self):
        d = nrg.classify("Tareq B at Reddit: old-employer, not contacted",
                         "LinkedIn profile shows shared employment at Company-25.")
        self.assertEqual(d.action, "REJECT")
        self.assertEqual(d.reason, "former_coworker_flag")

    def test_formerco_flag_is_nogo(self):
        d = nrg.classify("Former-coworker flag only: Tyler Papp, old-employer, not contacted",
                         "FormerCo. Gmail thread 1a00000000000003.")
        self.assertEqual((d.action, d.reason), ("REJECT", "no_go"))

    def test_real_interview_question_still_allowed(self):
        d = nrg.classify(
            "A Company-04 recruiter asked if you can talk Thursday. How should we handle this?",
            "https://www.linkedin.com/messaging/thread/abc",
        )
        self.assertEqual((d.action, d.reason), ("ALLOW", "active_interview_company"))


class RuleSourceWording(unittest.TestCase):
    def _read(self, rel: str) -> str:
        return (AQ / rel).read_text(encoding="utf-8")

    def test_rules_no_longer_ban_all_past_employers(self):
        banned = 'Never contact anyone who works or worked at any of Rodney\'s past employers'
        for rel in ("TASK_RULES.md", "playbooks/opportunity-sweep.md", "playbooks/agent-handoff.md"):
            text = self._read(rel)
            self.assertNotIn(banned, text, rel)
            self.assertIn("FormerCo and PartnerCo", text, rel)
            self.assertIn("t1462u", text, rel)
            self.assertIn("Company-25", text, rel)

    def test_linkedin_comment_kind_is_known(self):
        self.assertIn("linkedin_comment", policy.CONTACT_KINDS)
        self.assertIn("linkedin_comment", policy.KNOWN_KINDS)


if __name__ == "__main__":
    unittest.main()
