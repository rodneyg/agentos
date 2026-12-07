#!/usr/bin/env python3
"""t1444u: pre-send gate for scheduled outreach. Failures stay held with a reason.
Never sends mail. Isolated temp queue only."""
from __future__ import annotations

import os
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from _rt import Base, run  # noqa: F401

import presend_gate as pg
import send_queue

ET = ZoneInfo("America/Detroit")
LINE = "Happy Holidays! Hope you're well."
MON = datetime(2026, 11, 30, 6, 10, tzinfo=ET)

FRESH = (
    "Hey Frank,\n"
    f"{LINE}\n\n"
    "I'm a US based senior engineer and I'm writing about the Project Constellation RFP. "
    "I'd design the staff-editable site so records stay in sync with the public map.\n\n"
    "Thanks,\nRodney"
)


def _eval(**kw):
    defaults = dict(
        to="contact-84d21bc5@example.com",
        subject="Project Constellation RFP interest - Frank",
        body=FRESH,
        task="MON-1130-TOP10",
        when=MON,
    )
    defaults.update(kw)
    return pg.evaluate(**defaults)


class GateChecks(Base):
    def test_fresh_hey_greeting_passes(self):
        res = _eval()
        self.assertTrue(res["passed"], res)

    def test_hi_greeting_is_allowed_by_t1422u(self):
        body = FRESH.replace("Hey Frank,", "Hi Frank,")
        res = _eval(body=body)
        self.assertTrue(res["passed"], res)

    def test_missing_named_greeting_fails(self):
        body = FRESH.replace("Hey Frank,", "Dear Frank,")
        res = _eval(body=body)
        self.assertFalse(res["passed"], res)
        self.assertTrue(any("Hey/Hi/Hello" in r for r in res["reasons"]), res)

    def test_followup_must_not_use_holiday_line(self):
        body = (
            "Hi Mailtrap team,\n"
            f"{LINE}\n\n"
            "I'm writing again about sponsoring Beat The Odds.\n\nRodney"
        )
        res = _eval(to="contact-4c745410@example.com", subject="Podcast sponsor follow-up - Mailtrap",
                    body=body, task="cold-followup-20261130")
        self.assertFalse(res["passed"], res)
        self.assertTrue(any("follow-up" in r for r in res["reasons"]), res)

    def test_followup_without_holiday_line_ok_on_greeting(self):
        body = (
            "Hi Mailtrap team,\n\n"
            "I'm writing again about sponsoring Beat The Odds, the tech and AI podcast I co-host. "
            "I can send audience numbers or a one pager if that would help.\n\nRodney"
        )
        res = _eval(to="contact-4c745410@example.com", subject="Podcast sponsor follow-up - Mailtrap",
                    body=body, task="cold-followup-20261130")
        self.assertFalse(any(r.startswith("personalization: holiday") for r in res["reasons"]), res)
        self.assertFalse(any("Hey [name]" in r for r in res["reasons"]), res)

    def test_em_dash_fails(self):
        res = _eval(subject="Project Constellation RFP interest – Frank")
        self.assertFalse(res["passed"], res)
        self.assertTrue(any("dash" in r for r in res["reasons"]), res)

    def test_subject_form(self):
        res = _eval(subject="Project Constellation RFP interest")
        self.assertFalse(res["passed"], res)
        self.assertTrue(any("Topic - Name" in r for r in res["reasons"]), res)

    def test_person_61_in_to_blocked_bcc_ok(self):
        res = _eval(to="contact-acc81b57@example.com", subject="Note - Person-61",
                    body="Hey Person-61,\n" + LINE + "\n\nJust a note.\n\nRodney")
        self.assertFalse(res["passed"], res)
        self.assertEqual(res["exit_code"], pg.EXIT_CONTACT)
        ok = _eval(to="contact-8bde37e1@example.com", bcc="contact-acc81b57@example.com",
                   subject="Note - Person-03",
                   body="Hey Person-03,\n" + LINE + "\n\nI wanted to thank you again and share a short update on the roles I am looking at next, nothing urgent.\n\nRodney")
        self.assertTrue(ok["passed"], ok)

    def test_jacob_and_interview_domain_blocked(self):
        res = _eval(to="contact-38b2c7a3@example.com", subject="Role - Jake", name="Person-02",
                    body="Hey Jake,\n" + LINE + "\n\nWanted to follow the role.\n\nRodney")
        self.assertFalse(res["passed"], res)
        self.assertTrue(any("Person-02" in r or "company-10" in r or "interview" in r
                            for r in res["reasons"]), res)

    def test_same_person_second_email_same_day(self):
        other = {
            "send_at_et": "2026-11-30 06:05",
            "task": "MON-1130-TOP10",
            "to": "contact-3469df1a@example.com",
            "subject": "Website RFP - Ben",
            "status": "held-draft",
        }
        body = (
            "Hi Ben,\n\n"
            "Following my earlier note, here is my proposal quote for the site rewrite.\n\nRodney"
        )
        res = _eval(
            to="contact-3469df1a@example.com",
            subject="Website RFP proposal - Ben",
            body=body,
            task="MON-1130-DOCOMOMO-PROPOSAL",
            when=datetime(2026, 11, 30, 6, 50, tzinfo=ET),
            queue_rows=[other],
            self_key=("MON-1130-DOCOMOMO-PROPOSAL", "contact-3469df1a@example.com", "Website RFP proposal - Ben"),
        )
        self.assertFalse(res["passed"], res)
        self.assertEqual(res["exit_code"], pg.EXIT_DUP)
        self.assertTrue(any("same-person" in r for r in res["reasons"]), res)

    def test_privacy_llc_and_path(self):
        res = _eval(body="Hey Frank,\n" + LINE + "\n\nSee /Users/exampleowner/notes and the entity filing.\n\nRodney")
        self.assertFalse(res["passed"], res)
        self.assertTrue(any("business entity" in r or "path" in r for r in res["reasons"]), res)

    def test_bounced_address(self):
        ledger = [{"to": "contact-84d21bc5@example.com", "status": "bounced", "sent_at_et": "2026-11-20 09:00"}]
        res = _eval(ledger_rows=ledger)
        self.assertFalse(res["passed"], res)
        self.assertEqual(res["exit_code"], pg.EXIT_SUPPRESSION)

    def test_no_auto_release_phrases(self):
        self.assertTrue(pg.no_auto_release("T-18341 drafts only, no send authorized", "auto-release"))
        self.assertTrue(pg.no_auto_release("same-person second email; wait for reply", "manual-release"))
        self.assertFalse(pg.no_auto_release("Thanksgiving blackout; release Mon Nov 30", "auto-release when outreach_gate allows"))



    def test_reply_is_not_held_for_subject_form_or_length(self):
        res = _eval(
            to="contact-ec792c38@example.com",
            subject="Company-18 Eng Role: Person-67 / Rodney",
            body="Sounds great for 12:30 PM ET!",
            reply=True,
            thread_id="1a00000000000014",
            when=MON,
        )
        self.assertTrue(res["passed"], res)
        self.assertTrue(res["followup"])


    def test_disregard_note_is_followup(self):
        body = ("Hello,\n\n"
                "Please disregard my note from November 25. It was sent in error and did not reflect the RFP.\n\n"
                "I plan to bid on Phase 2 and have two budget questions.\n\nThanks,\nRodney")
        res = _eval(to="contact-169b55ea@example.com", subject="IACET-2026-MKT-01 Phase 2 question - IACET",
                    body=body, task="MON-1130-TOP10", when=MON)
        self.assertTrue(res["followup"], res)
        self.assertTrue(res["passed"], res)

    def test_earlier_same_person_email_still_passes(self):
        later = {
            "send_at_et": "2026-11-30 06:50",
            "task": "MON-1130-DOCOMOMO-PROPOSAL",
            "to": "contact-3469df1a@example.com",
            "subject": "Website RFP proposal - Ben",
            "status": "held-draft",
        }
        body = ("Hey Ben,\n" + LINE + "\n\n"
                "I'm a US based senior engineer and I'm preparing a proposal for the Docomomo website RFP due December 1. "
                "One question before I finalize scope: do you have a rough count of the site records today?\n\nThanks,\nRodney")
        res = _eval(
            to="contact-3469df1a@example.com",
            subject="Website RFP - Ben",
            body=body,
            task="MON-1130-TOP10",
            when=datetime(2026, 11, 30, 6, 5, tzinfo=ET),
            queue_rows=[later],
            self_key=("MON-1130-TOP10", "contact-3469df1a@example.com", "Website RFP - Ben"),
        )
        self.assertTrue(res["passed"], res)

class WiredIntoSendQueue(Base):
    def setUp(self):
        super().setUp()
        self._env_keys = [
            "SEND_QUEUE_PATH", "SEND_QUEUE_HOLDS_PATH", "SENT_LEDGER_PATH",
            "GMAIL_SENT_INDEX_PATH", "SEND_QUEUE_LOCK", "AQ_CONTACT_AS_OF", "AQ_ROOT",
        ]
        self._old_env = {k: os.environ.get(k) for k in self._env_keys}
        os.environ["SEND_QUEUE_PATH"] = str(self.queue / "send-queue.tsv")
        os.environ["SEND_QUEUE_HOLDS_PATH"] = str(self.queue / "send-queue-holds.tsv")
        os.environ["SENT_LEDGER_PATH"] = str(self.queue / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.queue / "gmail-sent-index.tsv")
        os.environ["SEND_QUEUE_LOCK"] = str(self.queue / "locks" / "send-queue.lock")
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-30 06:10"
        os.environ["AQ_ROOT"] = str(self.queue)
        (self.queue / "locks").mkdir(exist_ok=True)
        (self.queue / "send-queue.tsv").write_text(
            "send_at_et\ttask\tto\tsubject\tgmail_draft_id\tstatus\n"
        )
        (self.queue / "send-queue-holds.tsv").write_text(
            "send_at_et\ttask\tto\tsubject\tgmail_draft_id\tstatus\thold_reason\trelease_at_et\tresume_condition\n"
        )
        (self.queue / "sent-ledger.tsv").write_text(
            "sent_at_et\tto_norm\tsubject_norm\tbody_hash\tto\tsubject\tgmail_message_id\tthread_id\tsource\ttask\tstatus\n"
        )

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def test_preflight_presend_holds_bad_greeting_and_passes_hey(self):
        body = FRESH.replace("Hey Frank,", "Dear Frank,")
        self.assertFalse(send_queue.preflight_presend(
            to="contact-84d21bc5@example.com",
            subject="Project Constellation RFP interest - Frank",
            body=body,
            task="MON-1130-TOP10",
        ))
        self.assertTrue(send_queue.preflight_presend(
            to="contact-84d21bc5@example.com",
            subject="Project Constellation RFP interest - Frank",
            body=FRESH,
            task="MON-1130-TOP10",
        ))

    def test_should_not_release_unauthorized_hold(self):
        row = {
            "send_at_et": "2026-11-30 06:47",
            "release_at_et": "2026-11-30 06:47",
            "status": "held-draft",
            "hold_reason": "T-18341 drafts only, no send authorized by this ticket",
            "resume_condition": "auto-release when outreach_gate allows at release_at_et",
        }
        self.assertFalse(send_queue.should_release_hold(row, now=MON))

    def test_should_release_ordinary_blackout_hold_on_monday(self):
        row = {
            "send_at_et": "2026-11-30 06:12",
            "release_at_et": "2026-11-30 06:01",
            "status": "held-draft",
            "hold_reason": "Thanksgiving blackout; release Mon Nov 30",
            "resume_condition": "auto-release when outreach_gate allows at release_at_et",
        }
        self.assertTrue(send_queue.should_release_hold(row, now=MON))


if __name__ == "__main__":
    run()
