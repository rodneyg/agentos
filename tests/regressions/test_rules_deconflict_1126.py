"""Incident: rules deconfliction audit, Nov 26 2026 (Rodney t1416u).
Conflicts found between the central policy file and hard-coded copies:
1. Company-10 became an active interview Nov 25 but was in no list; Company-09 Studios was in
   config/policy_rules.json but missing from playbooks/apply-exclusions.txt.
2. needs_rodney_guard.ACTIVE_INTERVIEW lacked Company-05, Company-06, Company-09 Studios and Company-10, so asks
   about those threads were rejected as not allowed.
3. seed_next_queue.SCREEN_APPLY_EXTRA and templates/apply-task-rules.md still said Rodney
   PERMANENTLY authorized entering his phone and street address; Rodney declined that on Nov 25.
4. The screen apply brief said "do not skip for posting age" while apply_guard blocks old postings (PM-136).
Two-sided: the fixes must block the stale behavior and still allow name/email/ZIP/resume and
non-interview companies.
"""
import datetime as dt
from pathlib import Path
from _rt import Base, run
import needs_rodney_guard as nrg
import policy
import seed_next_queue as snq

TOOLS = Path(policy.__file__).resolve().parent
AQ = TOOLS.parent


class RulesDeconflict1126(Base):
    def test_policy_lists_company_10_and_company_09(self):
        names = [n.lower() for n in policy.interview_hold_companies()]
        self.assertIn("company-10", names)
        self.assertIn("company-09 studios", names)
        self.assertNotIn("acme robotics", names)
        defaults = [r["name"].lower() for r in policy.DEFAULT_RULES["interview_hold"]]
        self.assertEqual(sorted(defaults), sorted(names), "DEFAULT_RULES must mirror config/policy_rules.json")

    def test_needs_rodney_guard_follows_policy(self):
        for co in ("Company-10", "Company-05", "Company-06", "Company-09 Studios", "Company-04", "Company-07"):
            self.assertTrue(nrg.mentions_active_interview(f"Reply to the {co} recruiter about times"), co)
        self.assertFalse(nrg.mentions_active_interview("Reply to the Acme Robotics recruiter about times"))
        for row in policy.load_rules()["interview_hold"]:
            for needle in row.get("needles", []):
                self.assertIn(needle.lower(), nrg.active_interview_needles(), needle)

    def test_contact_guard_holds_company_10(self):
        import contact_send_guard as g
        self.assertIsNotNone(g.blocked("", name="Person-17", company="Company-10"))
        self.assertIsNotNone(g.blocked("contact-9550b8f8@example.com"))
        self.assertIsNone(g.blocked("", name="Person-17", company="Acme Robotics"))
        # hold (Rodney first), not the permanent always-block list
        self.assertFalse(g.always_block_reason("contact-9550b8f8@example.com", name="Person-44", company="Company-10"))

    def test_no_phone_or_address_authorization(self):
        brief = snq.APPLY_BODY
        tmpl = (AQ / "templates" / "apply-task-rules.md").read_text(encoding="utf-8")
        for text, label in ((brief, "seed_next_queue"), (tmpl, "apply-task-rules.md")):
            low = text.lower()
            self.assertNotIn("permanently authorizes entering his contact info", low, label)
            self.assertNotIn("name, email, phone, address", low, label)
            self.assertIn("skip-address-or-phone", low, label)
            # still allowed: name, email, ZIP and resume without asking
            self.assertIn("name, email", low, label)
            self.assertIn("zip", low, label)
            self.assertIn("resume", low, label)

    def test_posting_age_is_a_valid_skip(self):
        brief = snq.APPLY_BODY
        self.assertNotIn("Do not skip for routine questions, posting age", brief)
        self.assertIn("apply_guard.py exit 3", brief)
        self.assertIn("Do not skip for routine questions", brief)

    def test_task_rules_gate_names_every_hold(self):
        rules = (AQ / "TASK_RULES.md").read_text(encoding="utf-8")
        gate = rules.split("## Needs Rodney gate", 1)[1].split("\n## ", 1)[0]
        for name in policy.interview_hold_companies():
            self.assertIn(name, gate, name)
        self.assertNotIn("15-30 minute headless-suitable", rules)
        self.assertNotIn("TempleToss Dec 8 PH", rules)



    def test_rodney_answers_t1417s7094(self):
        """t1417s7094 (Nov 26 9:07 AM ET): recruiter scheduling, Eastern offers, no channel kills."""
        import datetime as dt
        from zoneinfo import ZoneInfo
        import offered_slots as o
        rules = policy.load_rules()
        self.assertNotIn("recruiter_reply", rules.get("require_rodney_flags") or [])
        self.assertEqual(rules.get("offer_timezone"), "America/Detroit")
        self.assertIs(rules.get("application_channel_kill"), False)
        ok, why = policy.may_kill_application_channel("jobs")
        self.assertFalse(ok)
        self.assertIn("never cut a whole application channel", why)
        # routine recruiter reply is not an authorization hold
        d = policy.check({"kind": "email", "to": "contact-2709f074@example.com", "subject": "Re: times", "body": "Thursday at 2 works",
                          "flags": ["recruiter_reply"], "caller": "test_rules_deconflict_1126",
                          "when": "2026-12-01T10:00:00-05:00"})
        self.assertNotEqual(d.rule, "authorization", d)
        d = policy.check({"kind": "email", "to": "contact-72105b8c@example.com", "subject": "Re: times", "body": "Thursday at 2 works",
                          "company": "Company-04", "flags": ["recruiter_reply"], "caller": "test_rules_deconflict_1126",
                          "when": "2026-12-01T10:00:00-05:00"})
        self.assertEqual(d.rule, "authorization", d)
        text = o.human(dt.datetime(2026, 12, 1, 16, 0, tzinfo=ZoneInfo("America/Detroit")))
        self.assertTrue(text.endswith(" ET"), text)
        self.assertNotIn("Pacific", text)


if __name__ == "__main__":
    run()
