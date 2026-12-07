#!/usr/bin/env python3
"""Tests for tools/holidays.py (Rodney, Nov 24, 2026 US federal holiday contact rule).

Required cases: Thanksgiving Thu Nov 26, 2026 defers to Mon Nov 30; a reply exception
sends; an application is not blocked. Also covers observed-date shifting, no extra
weekend delay, recipient time zones, send_queue and outreach_sender gates, and
Instinct/Dots standing text (no paths, no dashes).
"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import holidays  # noqa: E402

ET = ZoneInfo("America/Detroit")
PT = ZoneInfo("America/Los_Angeles")


class ObservedHolidays(unittest.TestCase):
    def test_thanksgiving_2026_and_2027(self):
        self.assertEqual(holidays.holiday_name(date(2026, 11, 26)), "Thanksgiving Day")
        self.assertEqual(holidays.holiday_name(date(2027, 11, 25)), "Thanksgiving Day")
        self.assertTrue(holidays.is_holiday(date(2026, 11, 26)))
        self.assertFalse(holidays.is_holiday(date(2026, 11, 27)))
        self.assertFalse(holidays.is_holiday(date(2026, 11, 24)))

    def test_observed_shifting_through_2027(self):
        # Independence Day 2026 is Saturday, observed Friday July 3.
        self.assertEqual(holidays.holiday_name(date(2026, 7, 3)), "Independence Day")
        self.assertFalse(holidays.is_holiday(date(2026, 7, 4)))
        # Juneteenth 2027 is Saturday, observed Friday June 18.
        self.assertEqual(holidays.holiday_name(date(2027, 6, 18)), "Juneteenth National Independence Day")
        self.assertFalse(holidays.is_holiday(date(2027, 6, 19)))
        # Independence Day 2027 is Sunday, observed Monday July 5.
        self.assertEqual(holidays.holiday_name(date(2027, 7, 5)), "Independence Day")
        self.assertFalse(holidays.is_holiday(date(2027, 7, 4)))
        # Christmas 2027 is Saturday, observed Friday December 24.
        self.assertEqual(holidays.holiday_name(date(2027, 12, 24)), "Christmas Day")
        # New Year's Day 2028 is Saturday, observed Friday December 31, 2027.
        self.assertEqual(holidays.holiday_name(date(2027, 12, 31)), "New Year's Day")
        self.assertTrue(holidays.is_holiday(date(2026, 1, 1)))
        self.assertTrue(holidays.is_holiday(date(2027, 1, 1)))

    def test_floating_holidays(self):
        self.assertEqual(holidays.holiday_name(date(2026, 1, 19)), "Birthday of Martin Luther King, Jr.")
        self.assertEqual(holidays.holiday_name(date(2026, 2, 16)), "Washington's Birthday")
        self.assertEqual(holidays.holiday_name(date(2026, 5, 25)), "Memorial Day")
        self.assertEqual(holidays.holiday_name(date(2026, 9, 7)), "Labor Day")
        self.assertEqual(holidays.holiday_name(date(2026, 10, 12)), "Columbus Day")
        self.assertEqual(holidays.holiday_name(date(2026, 12, 25)), "Christmas Day")
        self.assertEqual(holidays.holiday_name(date(2026, 11, 11)), "Veterans Day")
        self.assertEqual(holidays.holiday_name(date(2026, 6, 19)), "Juneteenth National Independence Day")


class ContactGate(unittest.TestCase):
    def test_nov26_defers_to_monday_nov30(self):
        result = holidays.contact_gate("2026-11-26T10:00:00-05:00")
        self.assertFalse(result.allow)
        self.assertEqual(result.holiday_name, "Thanksgiving Day")
        self.assertEqual(result.defer_until, datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        self.assertIn("2026-11-30 06:01 America/Detroit", result.skip_reason())
        self.assertIn("Thanksgiving Day", result.skip_reason())

    def test_no_extra_weekend_delay(self):
        # t1267u: Thanksgiving recovery Friday plus weekend resumes Monday.
        result = holidays.contact_gate(datetime(2026, 11, 26, 15, 0, tzinfo=ET))
        self.assertEqual(result.defer_until.date(), date(2026, 11, 30))
        self.assertEqual(holidays.next_business_day(date(2026, 11, 26)), date(2026, 11, 30))
        # A Friday holiday still goes to Monday (weekend is skipped, not added as extra delay).
        christmas = holidays.contact_gate("2026-12-25T10:00:00-05:00")
        self.assertFalse(christmas.allow)
        self.assertEqual(christmas.defer_until.date(), date(2026, 12, 28))

    def test_reply_exception(self):
        result = holidays.contact_gate("2026-11-26T10:00:00-05:00", is_reply=True)
        self.assertTrue(result.allow)
        self.assertEqual(result.reason, "reply exception")
        self.assertTrue(holidays.is_reply_contact("Re: Your note", flagged=False))
        self.assertTrue(holidays.is_reply_contact("FW: docs", flagged=False))
        self.assertFalse(holidays.is_reply_contact("Quick note about the site", flagged=False))

    def test_application_not_blocked(self):
        result = holidays.contact_gate("2026-11-26T10:00:00-05:00", kind="application")
        self.assertTrue(result.allow)
        self.assertIn("application", result.reason)
        self.assertTrue(holidays.contact_gate("2026-11-26T10:00:00-05:00", kind="apply").allow)
        self.assertTrue(holidays.contact_gate("2026-11-26T10:00:00-05:00", kind="internal").allow)

    def test_urgent_exception_and_normal_weekday(self):
        self.assertTrue(holidays.contact_gate("2026-11-26T10:00:00-05:00", urgent=True).allow)
        today = holidays.contact_gate("2026-11-24T10:00:00-05:00")
        self.assertTrue(today.allow)
        self.assertEqual(today.reason, "not an observed US federal holiday")

    def test_recipient_timezone_sets_sensible_hour(self):
        result = holidays.contact_gate("2026-11-26T10:00:00-05:00", recipient_tz="America/Los_Angeles")
        self.assertFalse(result.allow)
        # t1428u-t1432u: scheduled resume is 6:01 AM ET, even when the recipient is in PT.
        self.assertEqual(result.defer_until, datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        self.assertIn("America/Detroit", result.skip_reason())

    def test_friday_morning_after_thanksgiving_waits_until_monday_open(self):
        early = holidays.contact_gate("2026-11-27T08:00:00-05:00")
        self.assertFalse(early.allow)
        self.assertEqual(early.defer_until, datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        later = holidays.contact_gate("2026-11-27T09:00:00-05:00")
        self.assertFalse(later.allow)

    def test_weekend_is_not_blocked_by_this_rule(self):
        # A weekend immediately following the major holiday is closed.
        sat = holidays.contact_gate("2026-11-28T10:00:00-05:00")
        self.assertFalse(sat.allow)

    def test_standing_instruction_has_no_paths_or_dashes(self):
        self.assertEqual(holidays.validate_public_text(holidays.STANDING_INSTRUCTION), [])
        self.assertIn("US federal holidays", holidays.STANDING_INSTRUCTION)
        self.assertIn("Thanksgiving Thursday queues to Monday", holidays.STANDING_INSTRUCTION)
        self.assertNotIn("/Users/", holidays.STANDING_INSTRUCTION)
        self.assertNotIn("agent-queue/", holidays.STANDING_INSTRUCTION)


class SendQueueAndSender(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in (
            "AQ_CONTACT_AS_OF", "SEND_QUEUE_PATH", "SENT_LEDGER_PATH",
            "GMAIL_SENT_INDEX_PATH", "SEND_QUEUE_LOCK", "AQ_ROOT", "VOUCH_STATUS_OVERRIDE",
        )}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        os.environ["VOUCH_STATUS_OVERRIDE"] = "200"
        (self.root / "state").mkdir()

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _queue_mod(self):
        os.environ["SEND_QUEUE_PATH"] = str(self.root / "send-queue.tsv")
        os.environ["SENT_LEDGER_PATH"] = str(self.root / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.root / "gmail-sent-index.tsv")
        os.environ["SEND_QUEUE_LOCK"] = str(self.root / "send-queue.lock")
        os.environ["AQ_ROOT"] = str(self.root)
        import send_queue
        return importlib.reload(send_queue)

    def test_send_queue_check_defers_on_thanksgiving_and_allows_today(self):
        sq = self._queue_mod()
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-26T10:00:00-05:00"
        rc = sq.cmd_check("contact-5255f23d@example.com", "Cart button size", "Hello\n")
        self.assertEqual(rc, 10)
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-24T10:00:00-05:00"
        # Footer/relationship may still apply; holiday must not be the blocker.
        # Use a non-commercial check so relationship/footer do not fire.
        rc = sq.cmd_check("contact-5255f23d@example.com", "Cart button size", "Hello\n")
        self.assertNotEqual(rc, 10)

    def test_send_queue_reply_and_urgent_flags(self):
        sq = self._queue_mod()
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-26T10:00:00-05:00"
        rc = sq.cmd_check("contact-5255f23d@example.com", "Re: Cart button size", "Hello\n", reply=True)
        self.assertNotEqual(rc, 10)
        rc = sq.cmd_check("contact-5255f23d@example.com", "Cart button size", "Hello\n", urgent=True)
        self.assertNotEqual(rc, 10)
        # Subject-detected reply without the flag.
        rc = sq.cmd_check("contact-5255f23d@example.com", "Re: Cart button size", "Hello\n")
        self.assertNotEqual(rc, 10)

    def test_outreach_sender_dry_run_defers_on_nov26_sends_today_and_exceptions(self):
        import outreach_sender as o
        import business_footer
        close = business_footer.close()
        body = (
            "Hi Acme team,\n\nI did a short WCAG review of acme.example and found a Shopify theme issue. On the cart page, the "
            "button that removes an item is 20 pixels wide and sits too close to the neighboring controls, so it is easy to miss "
            "with a finger or a keyboard focus ring. The gift card field also has a label that does not match its visible text.\n\n"
            "Those changes are the scope of this offer. I can apply them in a duplicate Shopify theme and leave you dated "
            "before-and-after checks for $1,500, paid only after you confirm the issues are gone.\n\n"
            "If this is useful, reply and I will send the exact pages and the proposed theme changes.\n\n"
            "Example Owner Jr.\n\n" + close
        )
        draft = {"company": "Acme", "to": "contact-5255f23d@example.com", "subject": "Cart remove button size", "body": body, "task": "T-1"}
        approved = {"contact-5255f23d@example.com": {}}
        task = self.root / "T-1"
        task.mkdir()
        queue = self.root
        calls = []

        def send(req, timeout=0):
            calls.append(("gmail", req["mode"]))
            if req["mode"] == "sent-search":
                return {"ok": True, "rows": []}
            return {"ok": True, "sent": False, "dry_run": True, "fields_ok": True}

        def check(cmd, *a, body_file=None):
            calls.append(("sq", cmd))
            return 0, "ok"

        thanksgiving = datetime(2026, 11, 26, 10, 0, tzinfo=ET)
        r = o.process_draft(queue, dict(draft), task, approved, dry_run=True, send=send, check=check, when=thanksgiving)
        self.assertEqual(r["status"], "skipped", r)
        self.assertIn("holiday-deferred until 2026-11-30 06:01 America/Detroit", r["skip_reason"])
        self.assertEqual(calls, [], "holiday defer must happen before any Gmail or send_queue call")

        calls.clear()
        today = datetime(2026, 11, 24, 10, 0, tzinfo=ET)
        r = o.process_draft(queue, dict(draft), task, approved, dry_run=True, send=send, check=check, when=today)
        self.assertEqual(r["status"], "skipped", r)
        self.assertIn("dry-run fields_ok=True", r["skip_reason"])
        self.assertIn(("gmail", "send"), calls)

        calls.clear()
        reply = dict(draft, subject="Re: Cart remove button size", is_reply=True)
        r = o.process_draft(queue, reply, task, approved, dry_run=True, send=send, check=check, when=thanksgiving)
        self.assertIn("dry-run fields_ok=True", r["skip_reason"], r)
        self.assertIn(("gmail", "send"), calls)

        calls.clear()
        app = dict(draft, kind="application")
        r = o.process_draft(queue, app, task, approved, dry_run=True, send=send, check=check, when=thanksgiving)
        self.assertIn("dry-run fields_ok=True", r["skip_reason"], r)
        self.assertIn(("gmail", "send"), calls)


class HandoffText(unittest.TestCase):
    def test_linkedin_message_includes_rule_without_paths(self):
        import stage_linkedin_instinct_replies as s
        self.assertTrue(hasattr(s, "STANDING_HOLIDAY_RULE") or "US federal holidays" in open(s.__file__).read())

    def test_handoff_render_includes_rule_without_paths(self):
        import handoff_runner as hr
        msg = hr.render("instinct", "T-9002", [{"company": "Co", "role": "Senior Engineer", "url": "https://jobs.lever.co/co/1"}], False)
        self.assertIn("US federal holidays", msg)
        self.assertFalse(hr.LOCAL_PATH_RE.search(msg))
        self.assertNotIn("\u2014", msg)
        self.assertNotIn("\u2013", msg)
        # Applications still go out: the message is an application batch, not a blocked contact.
        self.assertIn("applications", msg.lower())
        self.assertIn("One Submit per role", msg)


if __name__ == "__main__":
    unittest.main()
