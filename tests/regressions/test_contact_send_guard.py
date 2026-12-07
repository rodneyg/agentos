"""Incident class: a Company-04 note went out Nov 25 2026 without Rodney seeing it first.
Guard: contact_send_guard blocks Company-04 and the rest of the active-interview list,
and always blocks Person-02, Person-01, FormerCo, and PartnerCo. A
RODNEY_APPROVED_CONTACT flag lifts interview-hold only for the named address,
never the always-block list. send_queue check/reserve/draft return exit 15.
"""
import os
import tempfile
from pathlib import Path

from _rt import Base, run

import contact_send_guard as g


class ContactSendGuard(Base):
    def test_company_04_address_blocked(self):
        reason = g.blocked("contact-3485ee2d@example.com", subject="engineering contract with Anthropic")
        self.assertTrue(reason and "Company-04" in reason)

    def test_company_04_reply_still_blocked(self):
        # The Nov 25 miss was on an existing thread. Replies must not bypass the guard.
        reason = g.blocked(
            "Person-64 <contact-3485ee2d@example.com>",
            subject="Re: engineering contract with Anthropic",
        )
        self.assertTrue(reason and "Company-04" in reason)
        reason2 = g.blocked("contact-6667a7d8@example.com", subject="Intro call follow-up")
        self.assertTrue(reason2 and "Company-04" in reason2)

    def test_interview_hold_companies(self):
        cases = [
            ("contact-1b6d4c1c@example.com", "Company-09"),
            ("contact-b10492bf@example.com", "Company-01"),
            ("contact-7a95af12@example.com", "Company-07"),
            ("contact-27e08931@example.com", "Company-05"),
            ("contact-035392ec@example.com", "Company-06"),
            ("contact-ed284d6a@example.com", "Company-08"),
            ("contact-4a153fbf@example.com", "Company-03"),
            ("contact-ac0054bb@example.com", "Company-11"),
        ]
        for addr, label in cases:
            reason = g.blocked(addr, subject="next steps")
            self.assertTrue(reason and label in reason, f"{addr} should be held for {label}: {reason}")

    def test_company_02_by_company_not_substring(self):
        self.assertTrue(g.blocked("hiring@example.com", company="Company-02", subject="role"))
        self.assertIsNone(g.blocked("alex@example.com", subject="a translated note"))

    def test_always_block_names_and_orgs(self):
        self.assertTrue(g.blocked("x@example.com", name="Person-02", subject="hello"))
        self.assertTrue(g.blocked("x@example.com", name="Person-01", subject="hello"))
        self.assertTrue(g.blocked("x@example.com", company="FormerCo", subject="hello"))
        self.assertTrue(g.blocked("contact-fc16484c@example.com", subject="hello"))

    def test_approval_lifts_interview_hold_only_for_named_address(self):
        td = Path(tempfile.mkdtemp(prefix="rodney-ok-"))
        (td / "RODNEY_APPROVED_CONTACT").write_text("contact-3485ee2d@example.com\n")
        self.assertIsNone(
            g.blocked("contact-3485ee2d@example.com", subject="engineering contract with Anthropic", task_dir=td)
        )
        self.assertTrue(
            g.blocked("contact-6667a7d8@example.com", subject="intro", task_dir=td),
            "approval for Person-64 must not lift Person-63",
        )

    def test_approval_never_lifts_always_block(self):
        td = Path(tempfile.mkdtemp(prefix="rodney-ok-"))
        (td / "RODNEY_APPROVED_CONTACT").write_text("contact02@example.com\n")
        reason = g.blocked("contact02@example.com", name="Person-02", subject="hello", task_dir=td)
        self.assertTrue(reason and "always blocked" in reason)

    def test_unrelated_address_allowed(self):
        self.assertIsNone(g.blocked("friend@example.com", subject="Quick hello"))

    def test_send_queue_check_returns_15_even_on_reply(self):
        import importlib
        import send_queue
        importlib.reload(send_queue)
        rc = send_queue.cmd_check(
            "contact-3485ee2d@example.com",
            "Re: engineering contract with Anthropic",
            "Hi Dan, following up.",
            reply=True,
            thread_id="1a0000000000000c",
        )
        self.assertEqual(rc, 15)
        rc_ok = send_queue.cmd_check("friend@example.com", "Quick hello", "Hi there, just checking in.")
        self.assertNotEqual(rc_ok, 15)

    def test_cli_exit_code(self):
        import subprocess
        py = Path(__file__).resolve().parents[2] / "tools" / "contact_send_guard.py"
        if not py.is_file():
            py = Path("/tmp/pm-contact-guard/contact_send_guard.py")
        blocked = subprocess.run(
            ["/usr/bin/python3", str(py), "--to", "contact-3485ee2d@example.com", "--subject", "engineering contract with Anthropic"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(blocked.returncode, 15)
        ok = subprocess.run(
            ["/usr/bin/python3", str(py), "--to", "friend@example.com", "--subject", "Quick hello"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(ok.returncode, 0)


if __name__ == "__main__":
    run()
